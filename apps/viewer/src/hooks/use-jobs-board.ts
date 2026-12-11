import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { nextSort, type SortDir } from "@ageval/shared/components/sortable-head";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";

import { fetchJobs, setDatasetQuery, type DatasetItem, type Job } from "@/lib/api";
import {
  emptyJobPref,
  loadJobPrefs,
  saveJobPrefs,
  type JobPref,
} from "@/lib/job-prefs";
import {
  BOARD_CHART_CHOICES,
  deriveJobFilterOptions,
  filterAndSortJobs,
  JOB_FILTER_KEYS,
  JOB_KIND_CHOICES,
  JOB_OPTIONAL_DEFAULT,
  JOB_OPTIONAL_IDS,
  PARETO_AXIS_CHOICES,
  readChoice,
  toChartSuites,
  type JobColumnId,
} from "@/lib/jobs-query";
import { jobStillRunning, SUITE_POLL_MS } from "@/lib/suite-pace";

export function useJobsBoard(routeKey: string, datasets: DatasetItem[]) {
  const datasetKey = datasets.some((item) => item.key === routeKey) ? routeKey : "";
  setDatasetQuery(datasetKey || null);

  const [jobs, setJobs] = useState<Job[]>([]);
  const [datasetId, setDatasetId] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState<string | null>("started");
  const [sortDir, setSortDir] = useState<SortDir>("desc");
  const [prefs, setPrefs] = useState<Record<string, JobPref>>({});
  const [selected, setSelected] = useState<Record<string, true>>({});
  const [reloadToken, setReloadToken] = useState(0);
  const [suiteTrialsHidden, setSuiteTrialsHidden] = useState(false);
  const [columns, setColumns] = useTableColumns(
    "ageval.viewer.columns.jobs",
    JOB_OPTIONAL_IDS,
    JOB_OPTIONAL_DEFAULT,
  );

  const kind = readChoice(params.get("kind"), JOB_KIND_CHOICES, "all");
  const source = params.get("source") || "all";
  const agent = params.get("agent") || "all";
  const model = params.get("model") || "all";
  const boardChart = readChoice(params.get("chart"), BOARD_CHART_CHOICES, "table");
  const paretoAxis = readChoice(params.get("axis"), PARETO_AXIS_CHOICES, "cost");

  const writeParam = useCallback(
    (
      key: string,
      value: string,
      fallback: string,
      extra?: (next: URLSearchParams) => void,
    ) => {
      setParams((prev) => {
        const next = new URLSearchParams(prev);
        if (!value || value === fallback) next.delete(key);
        else next.set(key, value);
        extra?.(next);
        return next;
      });
    },
    [setParams],
  );

  const clearFilters = useCallback(() => {
    setQuery("");
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const key of JOB_FILTER_KEYS) next.delete(key);
      return next;
    });
  }, [setParams]);

  useEffect(() => {
    if (!datasetKey) {
      setJobs([]);
      setDatasetId("");
      setError(null);
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    fetchJobs()
      .then((data) => {
        if (cancelled) return;
        setJobs(data.items || []);
        setDatasetId(data.dataset_id || "");
        setError(null);
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetKey, reloadToken]);

  const suiteLive =
    kind === "suite" && jobs.some((job) => job.source_kind !== "single" && jobStillRunning(job));

  useEffect(() => {
    if (!suiteLive || !datasetKey) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      fetchJobs()
        .then((data) => {
          if (cancelled) return;
          setJobs(data.items || []);
          setDatasetId(data.dataset_id || "");
          setError(null);
        })
        .catch((e: Error) => {
          if (!cancelled) setError(e.message);
        });
    }, SUITE_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [suiteLive, datasetKey]);

  useEffect(() => {
    setPrefs(loadJobPrefs(datasetId));
  }, [datasetId]);

  const writePrefs = useCallback(
    (next: Record<string, JobPref>) => {
      setPrefs(next);
      saveJobPrefs(datasetId, next);
    },
    [datasetId],
  );

  const prefFor = useCallback(
    (jobId: string): JobPref => prefs[jobId] || emptyJobPref(),
    [prefs],
  );

  const patchPref = useCallback(
    (jobId: string, patch: Partial<JobPref>) => {
      const merged: JobPref = { ...(prefs[jobId] || emptyJobPref()), ...patch };
      const next = { ...prefs };
      if (!merged.pinned && !merged.note.trim()) {
        delete next[jobId];
      } else {
        next[jobId] = merged;
      }
      writePrefs(next);
    },
    [prefs, writePrefs],
  );

  const filterOptions = useMemo(
    () => deriveJobFilterOptions(jobs, { kind, source, agent, model }),
    [jobs, kind, source, agent, model],
  );

  const filtered = useMemo(
    () =>
      filterAndSortJobs(jobs, {
        query,
        kind,
        source,
        showSourceFilter: filterOptions.showSourceFilter,
        agent,
        model,
        sortKey,
        sortDir,
        prefs,
      }),
    [
      jobs,
      query,
      kind,
      source,
      filterOptions.showSourceFilter,
      agent,
      model,
      sortKey,
      sortDir,
      prefs,
    ],
  );

  const showTrials =
    columns.includes("trials_total") || (kind === "suite" && !suiteTrialsHidden);
  const columnPickerValue: JobColumnId[] =
    showTrials && !columns.includes("trials_total")
      ? [...columns, "trials_total"]
      : columns;

  const onColumnsChange = useCallback(
    (next: JobColumnId[]) => {
      setColumns(next);
      if (kind === "suite") setSuiteTrialsHidden(!next.includes("trials_total"));
    },
    [kind, setColumns],
  );

  const suiteFinished = filtered.filter((job) => !jobStillRunning(job)).length;
  const suiteChart = kind === "suite" && boardChart !== "table";
  const chartSuites = useMemo(() => toChartSuites(filtered), [filtered]);

  const selectedVisible = filtered.filter((j) => selected[j.job_id]);
  const selectedCount = selectedVisible.length;
  const allVisibleSelected =
    filtered.length > 0 && selectedVisible.length === filtered.length;
  const someVisibleSelected = selectedVisible.length > 0 && !allVisibleSelected;

  const toggleOne = useCallback((jobId: string, next: boolean) => {
    setSelected((prev) => {
      const copy = { ...prev };
      if (next) copy[jobId] = true;
      else delete copy[jobId];
      return copy;
    });
  }, []);

  const toggleAllVisible = useCallback(
    (next: boolean) => {
      setSelected((prev) => {
        const copy = { ...prev };
        for (const job of filtered) {
          if (next) copy[job.job_id] = true;
          else delete copy[job.job_id];
        }
        return copy;
      });
    },
    [filtered],
  );

  const removeDeleted = useCallback(
    (jobIds: string[]) => {
      const nextPrefs = { ...prefs };
      const nextSelected = { ...selected };
      for (const id of jobIds) {
        delete nextPrefs[id];
        delete nextSelected[id];
      }
      writePrefs(nextPrefs);
      setSelected(nextSelected);
      setReloadToken((n) => n + 1);
    },
    [prefs, selected, writePrefs],
  );

  useEffect(() => {
    if (
      sortKey === "environment" ||
      sortKey === "started" ||
      sortKey === "trials_total"
    ) {
      const visible =
        columns.includes(sortKey) || (sortKey === "trials_total" && showTrials);
      if (!visible) {
        setSortKey(columns.includes("started") ? "started" : "job_name");
        setSortDir("desc");
      }
    }
  }, [columns, showTrials, sortKey]);

  const onSort = useCallback(
    (key: string) => {
      const next = nextSort(sortKey, sortDir, key);
      setSortKey(next.dir ? next.key : null);
      setSortDir(next.dir);
    },
    [sortKey, sortDir],
  );

  const duplicateLabels = useMemo(() => {
    const seen = new Set<string>();
    const dup = new Set<string>();
    for (const item of datasets) {
      if (seen.has(item.label)) dup.add(item.label);
      seen.add(item.label);
    }
    return dup;
  }, [datasets]);

  return {
    datasetKey,
    jobs,
    filtered,
    error,
    loading,
    searchParams: params,
    query,
    setQuery,
    kind,
    source,
    agent,
    model,
    boardChart,
    paretoAxis,
    writeParam,
    clearFilters,
    filterOptions,
    sortKey,
    sortDir,
    onSort,
    columns,
    showTrials,
    columnPickerValue,
    onColumnsChange,
    suiteFinished,
    suiteChart,
    chartSuites,
    selected,
    selectedVisible,
    selectedCount,
    allVisibleSelected,
    someVisibleSelected,
    toggleOne,
    toggleAllVisible,
    prefFor,
    patchPref,
    removeDeleted,
    duplicateLabels,
  };
}
