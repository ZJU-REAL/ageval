import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { nextSort, type SortDir } from "@ageval/shared/components/sortable-head";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";

import {
  fetchJobs,
  jobsQueryString,
  setDatasetQuery,
  type DatasetItem,
  type Job,
  type JobsFacets,
  type JobsQueryParams,
  type JobsResponse,
} from "@/lib/api";
import {
  emptyJobPref,
  loadJobPrefs,
  saveJobPrefs,
  type JobPref,
} from "@/lib/job-prefs";
import {
  BOARD_CHART_CHOICES,
  deriveJobFilterOptions,
  JOB_FILTER_KEYS,
  JOB_KIND_CHOICES,
  JOB_OPTIONAL_DEFAULT,
  JOB_OPTIONAL_IDS,
  orderPinnedJobs,
  PARETO_AXIS_CHOICES,
  readChoice,
  readPageParam,
  toChartSuites,
  type JobColumnId,
} from "@/lib/jobs-query";
import { jobStillRunning, SUITE_POLL_MS } from "@/lib/suite-pace";

const JOBS_PAGE_SIZE = 50;
const PREFETCH_TTL_MS = 15_000;
const PREFETCH_MAX_ENTRIES = 20;
const QUERY_DEBOUNCE_MS = 200;

type CacheEntry = {
  data: JobsResponse;
  fetchedAt: number;
};

export function useJobsBoard(routeKey: string, datasets: DatasetItem[]) {
  const datasetKey = datasets.some((item) => item.key === routeKey) ? routeKey : "";
  setDatasetQuery(datasetKey || null);

  const [jobs, setJobs] = useState<Job[]>([]);
  const [total, setTotal] = useState(0);
  const [pageSize, setPageSize] = useState(JOBS_PAGE_SIZE);
  const [finishedCount, setFinishedCount] = useState<number | null>(null);
  const [facets, setFacets] = useState<JobsFacets | null>(null);
  const [indexing, setIndexing] = useState(false);
  const [datasetId, setDatasetId] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [params, setParams] = useSearchParams();
  const [query, setQueryInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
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

  const cacheRef = useRef<Map<string, CacheEntry>>(new Map());
  const inflightRef = useRef<Map<string, Promise<JobsResponse>>>(new Map());
  const cacheEpochRef = useRef<number>(0);
  const lastDatasetRef = useRef<string>(datasetKey);
  const lastReloadRef = useRef<number>(reloadToken);
  const hasLoadedRef = useRef<boolean>(false);

  const invalidateCache = useCallback(() => {
    cacheEpochRef.current += 1;
    cacheRef.current.clear();
    inflightRef.current.clear();
  }, []);

  const kind = readChoice(params.get("kind"), JOB_KIND_CHOICES, "all");
  const source = params.get("source") || "all";
  const agent = params.get("agent") || "all";
  const model = params.get("model") || "all";
  const boardChart = readChoice(params.get("chart"), BOARD_CHART_CHOICES, "table");
  const paretoAxis = readChoice(params.get("axis"), PARETO_AXIS_CHOICES, "cost");
  const page = readPageParam(params.get("page"));

  const suiteChart = kind === "suite" && boardChart !== "table";

  const setPage = useCallback(
    (nextPage: number) => {
      const clamped = Math.max(1, Math.floor(nextPage));
      setParams((prev) => {
        const next = new URLSearchParams(prev);
        if (clamped <= 1) next.delete("page");
        else next.set("page", String(clamped));
        return next;
      });
    },
    [setParams],
  );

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
        if (key !== "page") next.delete("page");
        extra?.(next);
        return next;
      });
    },
    [setParams],
  );

  const setQuery = useCallback((next: string) => {
    setQueryInput(next);
  }, []);

  useEffect(() => {
    const trimmed = query.trim();
    if (trimmed === debouncedQuery) return;
    if (!trimmed) {
      setDebouncedQuery("");
      setPage(1);
      return;
    }
    const timer = window.setTimeout(() => {
      setDebouncedQuery(trimmed);
      setPage(1);
    }, QUERY_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [query, debouncedQuery, setPage]);

  const clearFilters = useCallback(() => {
    setQueryInput("");
    setDebouncedQuery("");
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const key of JOB_FILTER_KEYS) next.delete(key);
      return next;
    });
  }, [setParams]);

  const activeQuery = useMemo<JobsQueryParams>(() => {
    if (suiteChart) {
      return {
        kind: "suite",
        agent,
        model,
        q: debouncedQuery,
        sort: sortKey,
        dir: sortDir,
        includeChartRefs: boardChart === "waffle",
      };
    }
    return {
      page,
      pageSize: JOBS_PAGE_SIZE,
      kind,
      source: kind === "suite" ? "all" : source,
      agent,
      model,
      q: debouncedQuery,
      sort: sortKey,
      dir: sortDir,
      includeChartRefs: false,
    };
  }, [
    suiteChart,
    boardChart,
    page,
    kind,
    source,
    agent,
    model,
    debouncedQuery,
    sortKey,
    sortDir,
  ]);

  const activeCacheKey = useMemo(
    () => `${datasetKey}\0${jobsQueryString(activeQuery)}`,
    [datasetKey, activeQuery],
  );

  const putCache = useCallback((key: string, data: JobsResponse) => {
    const cache = cacheRef.current;
    if (cache.has(key)) cache.delete(key);
    cache.set(key, { data, fetchedAt: Date.now() });
    while (cache.size > PREFETCH_MAX_ENTRIES) {
      const oldest = cache.keys().next().value;
      if (oldest === undefined) break;
      cache.delete(oldest);
    }
  }, []);

  const readCache = useCallback((key: string): JobsResponse | null => {
    const entry = cacheRef.current.get(key);
    if (!entry) return null;
    if (Date.now() - entry.fetchedAt > PREFETCH_TTL_MS) {
      cacheRef.current.delete(key);
      return null;
    }
    return entry.data;
  }, []);

  const fetchWithDedup = useCallback(
    (key: string, q: JobsQueryParams): Promise<JobsResponse> => {
      const existing = inflightRef.current.get(key);
      if (existing) return existing;
      const epoch = cacheEpochRef.current;
      const promise = fetchJobs(q)
        .then((data) => {
          if (epoch === cacheEpochRef.current) {
            putCache(key, data);
            if (typeof data.page === "number" && q.page != null && data.page !== q.page) {
              const clampedKey = `${datasetKey}\0${jobsQueryString({ ...q, page: data.page })}`;
              putCache(clampedKey, data);
            }
          }
          return data;
        })
        .finally(() => {
          if (inflightRef.current.get(key) === promise) {
            inflightRef.current.delete(key);
          }
        });
      inflightRef.current.set(key, promise);
      return promise;
    },
    [datasetKey, putCache],
  );

  const applyResponse = useCallback(
    (data: JobsResponse) => {
      const items = data.items || [];
      setJobs(items);
      setTotal(data.total ?? data.count ?? items.length);
      setPageSize(data.page_size ?? JOBS_PAGE_SIZE);
      setFinishedCount(
        typeof data.finished_count === "number" ? data.finished_count : null,
      );
      setFacets(data.facets ?? null);
      setIndexing(Boolean(data.indexing));
      setDatasetId(data.dataset_id || "");
      setError(null);
      if (typeof data.page === "number" && data.page !== page && !suiteChart) {
        setPage(data.page);
      }
    },
    [page, setPage, suiteChart],
  );

  const scheduleNextPagePrefetch = useCallback(
    (data: JobsResponse, settledQuery: JobsQueryParams) => {
      if (suiteChart || settledQuery.page == null || !datasetKey) return;
      const current = data.page ?? settledQuery.page;
      const size = data.page_size ?? settledQuery.pageSize ?? JOBS_PAGE_SIZE;
      const resolvedTotal = data.total ?? data.count ?? 0;
      if (current * size >= resolvedTotal) return;
      const nextQuery: JobsQueryParams = { ...settledQuery, page: current + 1 };
      const nextKey = `${datasetKey}\0${jobsQueryString(nextQuery)}`;
      if (readCache(nextKey) || inflightRef.current.has(nextKey)) return;
      void fetchWithDedup(nextKey, nextQuery).catch(() => {
        // Best-effort background prefetch; foreground navigation will retry.
      });
    },
    [datasetKey, fetchWithDedup, readCache, suiteChart],
  );

  useEffect(() => {
    const datasetChanged = lastDatasetRef.current !== datasetKey;
    const forceReload = lastReloadRef.current !== reloadToken;
    if (datasetChanged || forceReload) {
      invalidateCache();
      lastDatasetRef.current = datasetKey;
      lastReloadRef.current = reloadToken;
      if (datasetChanged) hasLoadedRef.current = false;
    }

    if (!datasetKey) {
      hasLoadedRef.current = false;
      setJobs([]);
      setTotal(0);
      setFinishedCount(null);
      setFacets(null);
      setIndexing(false);
      setDatasetId("");
      setError(null);
      setLoading(false);
      return;
    }

    if (!forceReload) {
      const cached = readCache(activeCacheKey);
      if (cached) {
        hasLoadedRef.current = true;
        applyResponse(cached);
        setLoading(false);
        scheduleNextPagePrefetch(cached, activeQuery);
        return;
      }
    }

    if (datasetChanged || !hasLoadedRef.current || activeQuery.includeChartRefs) {
      setLoading(true);
    }

    let cancelled = false;
    fetchWithDedup(activeCacheKey, activeQuery)
      .then((data) => {
        if (cancelled) return;
        hasLoadedRef.current = true;
        applyResponse(data);
        scheduleNextPagePrefetch(data, activeQuery);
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
  }, [
    datasetKey,
    activeCacheKey,
    activeQuery,
    reloadToken,
    applyResponse,
    fetchWithDedup,
    invalidateCache,
    readCache,
    scheduleNextPagePrefetch,
  ]);

  const suiteLive =
    indexing ||
    jobs.some((job) => job.source_kind !== "single" && jobStillRunning(job));

  useEffect(() => {
    if (!suiteLive || !datasetKey) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      fetchJobs(activeQuery)
        .then((data) => {
          if (cancelled) return;
          invalidateCache();
          putCache(activeCacheKey, data);
          applyResponse(data);
        })
        .catch((e: Error) => {
          if (!cancelled) setError(e.message);
        });
    }, SUITE_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [
    suiteLive,
    datasetKey,
    activeQuery,
    activeCacheKey,
    applyResponse,
    invalidateCache,
    putCache,
  ]);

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
    () => deriveJobFilterOptions(facets, jobs, { kind, source, agent, model }),
    [facets, jobs, kind, source, agent, model],
  );

  const filtered = useMemo(() => orderPinnedJobs(jobs, prefs), [jobs, prefs]);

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

  const suiteFinished =
    finishedCount ?? filtered.filter((job) => !jobStillRunning(job)).length;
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
      invalidateCache();
      setReloadToken((n) => n + 1);
    },
    [invalidateCache, prefs, selected, writePrefs],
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
      setPage(1);
    },
    [sortKey, sortDir, setPage],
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

  const hasActiveFilters =
    kind !== "all" ||
    source !== "all" ||
    agent !== "all" ||
    model !== "all" ||
    query.trim() !== "";
  const hasAnyJobs =
    (facets?.kind.length ?? 0) > 0 || total > 0 || jobs.length > 0;

  return {
    datasetKey,
    jobs,
    filtered,
    total,
    page,
    setPage,
    pageSize,
    indexing,
    hasActiveFilters,
    hasAnyJobs,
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
