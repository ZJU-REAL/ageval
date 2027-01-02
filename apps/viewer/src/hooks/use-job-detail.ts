import { useCallback, useEffect, useMemo, useState } from "react";

import { nextSort, type SortDir } from "@ageval/shared/components/sortable-head";

import {
  fetchJob,
  fetchJobOverlayFile,
  fetchJobOverlays,
  setDatasetQuery,
  type Job,
  type JobPaceTask,
  type JobTaskPage,
  type TaskRow,
  type TreeEntry,
} from "@/lib/api";
import { jobStillRunning, SUITE_POLL_MS } from "@/lib/suite-pace";

const TASK_PAGE_SIZE = 50;

export function useJobDetail(datasetKey: string, jobId: string) {
  setDatasetQuery(datasetKey);

  const [job, setJob] = useState<Job | null>(null);
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [pace, setPace] = useState<JobPaceTask[]>([]);
  const [reasons, setReasons] = useState<string[]>([]);
  const [total, setTotal] = useState(0);
  const [pageSize, setPageSize] = useState(TASK_PAGE_SIZE);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [sortKey, setSortKey] = useState<string | null>("task_id");
  const [sortDir, setSortDir] = useState<SortDir>("asc");
  const [reason, setReason] = useState("all");
  const [page, setPage] = useState(1);

  const scopeKey = `${datasetKey}\0${jobId}`;
  const [scope, setScope] = useState(scopeKey);
  if (scope !== scopeKey) {
    setScope(scopeKey);
    setJob(null);
    setTasks([]);
    setPace([]);
    setReasons([]);
    setTotal(0);
    setError(null);
    setReady(false);
    setSortKey("task_id");
    setSortDir("asc");
    setReason("all");
    setPage(1);
  }

  const [overlayTree, setOverlayTree] = useState<TreeEntry[]>([]);
  const [overlayPath, setOverlayPath] = useState<string | null>(null);
  const [overlayContent, setOverlayContent] = useState<string | null>(null);
  const [overlayTreeLoading, setOverlayTreeLoading] = useState(false);
  const [overlayFileLoading, setOverlayFileLoading] = useState(false);
  const [overlayNote, setOverlayNote] = useState<string | null>(null);

  const taskPage = useMemo<JobTaskPage>(
    () => ({
      page,
      pageSize: TASK_PAGE_SIZE,
      reason,
      sort: sortKey,
      dir: sortDir,
    }),
    [page, reason, sortKey, sortDir],
  );

  const applyJob = useCallback((data: Awaited<ReturnType<typeof fetchJob>>) => {
    setJob(data.job);
    setTasks(data.tasks || []);
    setPace(data.pace || []);
    setReasons(data.reasons || []);
    setTotal(data.total ?? data.task_count ?? (data.tasks || []).length);
    setPageSize(data.page_size || TASK_PAGE_SIZE);
    const reported = data.page;
    if (typeof reported === "number") {
      setPage((current) => (reported !== current ? reported : current));
    }
    setError(null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchJob(jobId, taskPage)
      .then((data) => {
        if (!cancelled) applyJob(data);
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setReady(true);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetKey, jobId, taskPage, applyJob]);

  const chartTasks = pace.length > 0 ? pace : tasks;
  const suiteOpen =
    job?.source_kind !== "single" &&
    (jobStillRunning(job ?? {}) ||
      chartTasks.some((task) => {
        const status = (task.status || "").toUpperCase();
        return status === "PENDING" || status === "RUNNING" || status === "CANCELLING";
      }));

  useEffect(() => {
    if (!ready || !suiteOpen) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      fetchJob(jobId, taskPage)
        .then((data) => {
          if (!cancelled) applyJob(data);
        })
        .catch((e: Error) => {
          if (!cancelled) setError(e.message);
        });
    }, SUITE_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [datasetKey, jobId, ready, suiteOpen, taskPage, applyJob]);

  const overlayPrefixes = job?.overlays ?? [];

  useEffect(() => {
    if (!overlayPrefixes.length) {
      setOverlayTree([]);
      setOverlayPath(null);
      setOverlayContent(null);
      setOverlayNote(null);
      return;
    }
    let cancelled = false;
    setOverlayTreeLoading(true);
    fetchJobOverlays(jobId)
      .then((data) => {
        if (cancelled) return;
        const items = data.items || [];
        setOverlayTree(items);
        setOverlayPath(items[0]?.path ?? null);
      })
      .catch((err: Error) => {
        if (!cancelled) {
          setOverlayTree([]);
          setOverlayNote(err.message);
        }
      })
      .finally(() => {
        if (!cancelled) setOverlayTreeLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetKey, jobId, overlayPrefixes.length]);

  useEffect(() => {
    if (!overlayPath) {
      setOverlayContent(null);
      return;
    }
    let cancelled = false;
    setOverlayFileLoading(true);
    fetchJobOverlayFile(jobId, overlayPath)
      .then((data) => {
        if (cancelled) return;
        setOverlayContent(data.content ?? null);
        setOverlayNote(
          data.note ||
            (data.encoding === "redacted"
              ? "Content hidden."
              : data.truncated
                ? "truncated preview"
                : null),
        );
      })
      .catch((err: Error) => {
        if (!cancelled) {
          setOverlayContent(null);
          setOverlayNote(err.message);
        }
      })
      .finally(() => {
        if (!cancelled) setOverlayFileLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetKey, jobId, overlayPath]);

  const reasonOptions =
    reason !== "all" && !reasons.includes(reason) ? [...reasons, reason] : reasons;

  const onSort = useCallback(
    (key: string) => {
      const next = nextSort(sortKey, sortDir, key);
      setSortKey(next.dir ? next.key : null);
      setSortDir(next.dir);
      setPage(1);
    },
    [sortKey, sortDir],
  );

  const onReasonChange = useCallback((next: string) => {
    setReason(next);
    setPage(1);
  }, []);

  return {
    job,
    tasks,
    chartTasks,
    total,
    page,
    setPage,
    pageSize,
    error,
    ready,
    sortKey,
    sortDir,
    onSort,
    reason,
    reasonOptions,
    onReasonChange,
    overlayPrefixes,
    overlayTree,
    overlayPath,
    setOverlayPath,
    overlayContent,
    overlayTreeLoading,
    overlayFileLoading,
    overlayNote,
  };
}
