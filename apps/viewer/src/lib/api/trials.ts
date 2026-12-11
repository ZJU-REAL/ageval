import type { TrajectoryStep, Trial } from "@ageval/shared/lib/trial-types";

import { getJson, type Breadcrumb, type TreeEntry } from "./client";
import type { Job, PreviousAttempt, TaskRow } from "./jobs";

export type { TrajectoryStep, Trial } from "@ageval/shared/lib/trial-types";

export function fetchJobTask(jobId: string, taskId: string) {
  return getJson<{
    ok: boolean;
    job: Job;
    task: TaskRow;
    trials: Trial[];
    agent_label?: string;
    model_label?: string;
    reasoning_effort?: string;
    provider_label?: string;
    dataset?: string;
    commands?: Record<string, string>;
    run_command?: string;
    breadcrumb: Breadcrumb[];
    note?: string;
  }>(
    `/api/jobs/${encodeURIComponent(jobId)}/tasks/${encodeURIComponent(taskId)}`,
  );
}

function trialBase(jobId: string, taskId: string, runId: string) {
  return `/api/jobs/${encodeURIComponent(jobId)}/tasks/${encodeURIComponent(taskId)}/trials/${encodeURIComponent(runId)}`;
}

export function fetchTrial(jobId: string, taskId: string, runId: string) {
  return getJson<{
    ok: boolean;
    job: Job;
    task_id: string;
    trial: Trial;
    result?: Record<string, unknown> | null;
    prev_run_id?: string | null;
    next_run_id?: string | null;
    sibling_run_ids?: string[];
    slot_current_run_id?: string | null;
    slot_current_started_at?: string | null;
    slot_previous?: PreviousAttempt[];
    commands?: Record<string, string>;
    run_command?: string;
    breadcrumb: Breadcrumb[];
    note?: string;
  }>(trialBase(jobId, taskId, runId));
}

export function fetchTrialTree(
  jobId: string,
  taskId: string,
  runId: string,
  scope: string,
) {
  const q = new URLSearchParams({ scope });
  return getJson<{
    ok: boolean;
    run_id: string;
    scope: string;
    entries: TreeEntry[];
    /** Virtual profile groups for Agent tab (paths stay real) */
    groups?: Array<{
      key: string;
      profile_id?: string | null;
      label?: string;
    }> | null;
    truncated?: boolean;
    note?: string;
  }>(`${trialBase(jobId, taskId, runId)}/tree?${q}`);
}

export function fetchTrialFile(
  jobId: string,
  taskId: string,
  runId: string,
  path: string,
) {
  const q = new URLSearchParams({ path });
  return getJson<{
    ok: boolean;
    run_id: string;
    path: string;
    name: string;
    size: number;
    media_type: string;
    encoding: string;
    truncated?: boolean;
    content?: string | null;
    note?: string;
  }>(`${trialBase(jobId, taskId, runId)}/file?${q}`);
}

export function fetchTrialTrajectory(jobId: string, taskId: string, runId: string) {
  return getJson<{
    ok: boolean;
    run_id: string;
    task_id: string;
    steps: TrajectoryStep[];
    step_count: number;
    invocations: Array<{
      dirname: string;
      invocation_id?: string;
      profile_id?: string;
      executor_kind?: string;
      model?: string;
      status?: string;
      step_count?: number;
      has_trajectory?: boolean;
    }>;
    truncated?: boolean;
    note?: string;
  }>(`${trialBase(jobId, taskId, runId)}/trajectory`);
}

export function fetchTrialObservation(jobId: string, taskId: string, runId: string) {
  return getJson<{
    ok: boolean;
    run_id: string;
    task_id: string;
    steps: TrajectoryStep[];
    step_count: number;
    truncated?: boolean;
    note?: string;
  }>(`${trialBase(jobId, taskId, runId)}/observation`);
}

export function fetchTrialPackageFile(
  jobId: string,
  taskId: string,
  runId: string,
  path: string,
) {
  const q = new URLSearchParams({ path });
  return getJson<{
    ok: boolean;
    run_id: string;
    path: string;
    name: string;
    size: number;
    encoding: string;
    truncated?: boolean;
    content?: string | null;
    note?: string;
  }>(`${trialBase(jobId, taskId, runId)}/package-file?${q}`);
}
