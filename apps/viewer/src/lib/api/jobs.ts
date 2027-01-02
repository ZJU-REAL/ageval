import type { ForkMarkData } from "@ageval/shared/components/trial/fork-mark";
import type { ReplayMarkData } from "@ageval/shared/components/trial/replay-mark";

import { getJson, requestJson, type TreeEntry } from "./client";

export type PreviousAttempt = {
  run_id?: string | null;
  status?: string | null;
  score?: number | null;
  attempt_index?: number | null;
  started_at?: string | null;
  replaced_at?: string | null;
};

export type Job = {
  job_id: string;
  job_name: string;
  source: string;
  /** suite = .ageval/suite-runs; single = one-off ageval run Attempt. */
  source_kind?: "suite" | "single" | string;
  dataset_id?: string | null;
  dataset_version?: string | null;
  /** Locked package identity: dataset_id@version from summary or lock. */
  dataset_ref?: string | null;
  agent_label?: string;
  model_label?: string;
  fork?: ForkMarkData | null;
  replay?: ReplayMarkData | null;
  reasoning_effort?: string;
  overlays?: string[];
  provider_label?: string;
  environment?: string;
  result?: number | null;
  pass_rate?: number | null;
  mean_score?: number | null;
  /** Observational suite metrics, including usage when the summary stored it. */
  metrics?: Record<string, unknown> | null;
  /** Per-task trial squares for the suite waffle. Suite rows only. */
  task_refs?: Array<{
    task_id?: string;
    status?: string | null;
    score?: number | null;
    run_id?: string | null;
    n?: number | null;
    c?: number | null;
    attempt_run_ids?: string[];
    has_attempt_content?: boolean;
    previous?: Array<{
      run_id?: string | null;
      status?: string | null;
      score?: number | null;
      attempt_index?: number | null;
    }>;
  }> | null;
  started?: string | null;
  duration?: string | null;
  trials_done?: number;
  trials_total?: number;
  /** Suite progress: running / cancelling while the suite is open, else a terminal label. */
  status?: string | null;
  exit_code?: number | null;
  task_count?: number;
  task_id?: string | null;
  run_id?: string | null;
  n_attempts?: number | null;
  note?: string;
};

export type TaskRow = {
  task_id: string;
  status?: string | null;
  score?: number | null;
  run_id?: string | null;
  error?: string | { phase?: string | null; title?: string; message?: string } | null;
  limit?: string | null;
  exit_code?: number | null;
  agent_label?: string;
  model_label?: string;
  reasoning_effort?: string;
  provider_label?: string;
  dataset?: string | null;
  duration?: string | null;
  /** Mean Attempt wall time in milliseconds, when evidence has phase_timing. */
  duration_ms?: number | null;
  /** Latest Attempt finish stamp. The pace board orders recent tasks on this. */
  finished_at?: string | null;
  n?: number | null;
  attempt_run_ids?: string[];
  previous?: PreviousAttempt[];
};

type DeletePath = {
  locator: string;
  bytes: number;
  role: "suite" | "attempt" | string;
  exists: boolean;
  run_id?: string;
};

export type DeletePreview = {
  ok: boolean;
  job_id: string;
  kind: "suite" | "single" | string;
  can_delete: boolean;
  paths: DeletePath[];
  bytes: number;
  cascade_run_ids: string[];
  confirm_token: string;
  error?: { code?: string; message?: string } | null;
  warning?: { code?: string; message?: string } | null;
};

type DeleteResult = {
  ok: boolean;
  job_id: string;
  kind: "suite" | "single" | string;
  deleted: string[];
  missing: string[];
  bytes: number;
  cascade_run_ids: string[];
};

export type SnapshotShareState = {
  ok: boolean;
  shared: boolean;
  url?: string;
  token?: string;
  path?: string;
  suite_run_id?: string;
  run_id?: string;
  mode?: string;
};

/** Slim row for the suite duration plot. One entry per task, not one page. */
export type JobPaceTask = {
  task_id: string;
  status?: string | null;
  score?: number | null;
  duration_ms?: number | null;
  finished_at?: string | null;
  run_id?: string | null;
  attempt_run_ids?: string[];
};

export type JobTaskPage = {
  page: number;
  pageSize: number;
  reason?: string;
  sort?: string | null;
  dir?: "asc" | "desc" | null;
};

export function fetchDeletePreview(jobId: string) {
  return getJson<DeletePreview>(
    `/api/jobs/${encodeURIComponent(jobId)}/delete-preview`,
  );
}

export function deleteJob(jobId: string, confirmToken: string) {
  const q = new URLSearchParams({ confirm: confirmToken });
  return requestJson<DeleteResult>(
    `/api/jobs/${encodeURIComponent(jobId)}?${q}`,
    { method: "DELETE" },
  );
}

export type JobsFacets = {
  kind: string[];
  source: string[];
  agent: string[];
  model: string[];
};

export type JobsQueryParams = {
  page?: number;
  pageSize?: number;
  kind?: string;
  source?: string;
  agent?: string;
  model?: string;
  q?: string;
  sort?: string | null;
  dir?: "asc" | "desc" | null;
  includeChartRefs?: boolean;
};

export type JobsResponse = {
  ok: boolean;
  items: Job[];
  count: number;
  total?: number;
  page?: number;
  page_size?: number;
  finished_count?: number;
  facets?: JobsFacets;
  indexing?: boolean;
  dataset_id?: string;
  version?: string;
  root?: string;
  commands?: Record<string, string>;
};

export function jobsQueryString(query?: JobsQueryParams): string {
  const params = new URLSearchParams();
  if (query?.page != null) {
    params.set("page", String(query.page));
    params.set("page_size", String(query.pageSize ?? 50));
  }
  if (query?.kind && query.kind !== "all") params.set("kind", query.kind);
  if (query?.source && query.source !== "all") params.set("source", query.source);
  if (query?.agent && query.agent !== "all") params.set("agent", query.agent);
  if (query?.model && query.model !== "all") params.set("model", query.model);
  const q = query?.q?.trim();
  if (q) params.set("q", q);
  if (query?.sort && query?.dir) {
    params.set("sort", query.sort);
    params.set("dir", query.dir);
  }
  if (query?.includeChartRefs) params.set("include", "chart_refs");
  return params.toString();
}

export function fetchJobs(query?: JobsQueryParams) {
  const qs = jobsQueryString(query);
  return getJson<JobsResponse>(`/api/jobs${qs ? `?${qs}` : ""}`);
}

export function fetchJobOverlays(jobId: string) {
  return getJson<{
    ok: boolean;
    items: TreeEntry[];
    prefixes?: string[];
  }>(`/api/jobs/${encodeURIComponent(jobId)}/overlays`);
}

export function fetchJobOverlayFile(jobId: string, filePath: string) {
  const q = new URLSearchParams({ path: filePath });
  return getJson<{
    ok: boolean;
    path: string;
    name?: string;
    size: number;
    media_type?: string;
    encoding: string;
    truncated?: boolean;
    content: string | null;
    note?: string;
  }>(`/api/jobs/${encodeURIComponent(jobId)}/overlays/file?${q.toString()}`);
}

function sharePath(jobId: string, runId?: string): string {
  const params = new URLSearchParams();
  if (runId) params.set("run_id", runId);
  const query = params.toString();
  const path = `/api/jobs/${encodeURIComponent(jobId)}/share`;
  return query ? `${path}?${query}` : path;
}

export function fetchSnapshotShare(jobId: string, runId?: string) {
  return requestJson<SnapshotShareState>(sharePath(jobId, runId), { method: "GET" });
}

export function createSnapshotShare(jobId: string, runId?: string, live = false) {
  return requestJson<SnapshotShareState>(sharePath(jobId, runId), {
    method: "POST",
    body: live ? { live: true } : undefined,
  });
}

export function revokeSnapshotShare(jobId: string, runId?: string) {
  return requestJson<SnapshotShareState>(sharePath(jobId, runId), {
    method: "DELETE",
  });
}

export function fetchJob(jobId: string, taskPage?: JobTaskPage) {
  const params = new URLSearchParams();
  if (taskPage) {
    params.set("page", String(taskPage.page));
    params.set("page_size", String(taskPage.pageSize));
    if (taskPage.reason && taskPage.reason !== "all") params.set("reason", taskPage.reason);
    if (taskPage.sort && taskPage.dir) {
      params.set("sort", taskPage.sort);
      params.set("dir", taskPage.dir);
    }
  }
  const qs = params.toString();
  return getJson<{
    ok: boolean;
    job: Job;
    tasks: TaskRow[];
    task_count: number;
    total?: number;
    page?: number;
    page_size?: number;
    pace?: JobPaceTask[];
    reasons?: string[];
    commands?: Record<string, string>;
    note?: string;
  }>(`/api/jobs/${encodeURIComponent(jobId)}${qs ? `?${qs}` : ""}`);
}
