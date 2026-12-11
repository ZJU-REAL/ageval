/** Suites, attempts, result shares, anonymous snapshot shares, and suite plugin resolution. */

import type { AgentRefLink } from "./agents";
import {
  encodeFilePath,
  requestJson,
  type FileContent,
  type FileItem,
} from "./client";
import {
  environmentFromOverlay,
  overlayAgentProfiles,
  type JobOverlay,
} from "./overlays";
import type { PackageRelease, SuitePluginRef } from "./packages";

export type ResultShare = {
  result_kind: string;
  result_id: string;
  target_type: string;
  target_id: string;
  created_at?: number;
};

export type SuiteRow = {
  suite_run_id: string;
  dataset_id?: string;
  dataset_version?: string;
  visibility?: string;
  pass_rate?: number | null;
  mean_score?: number | null;
  /**
   * Observational suite metrics blob (Registry metrics_json).
   * May include pass_at_k / pass_power_k / n_attempts / k_values / per_task.
   * Never suite-level PASS.
   */
  metrics?: Record<string, unknown>;
  task_refs?: Array<{
    task_id?: string;
    status?: string | null;
    score?: number | null;
    run_id?: string | null;
    error?: string | { phase?: string | null; title?: string; message?: string } | null;
    limit?: string | null;
    /** Multi-attempt sample counts. */
    n?: number | null;
    c?: number | null;
    /** All attempt run_ids for audit / --with-attempts. */
    attempt_run_ids?: string[];
    /** True when full Attempt evidence archive is present on Registry. */
    has_attempt_content?: boolean;
    /** Per-attempt start when the upload wrote it. */
    started_at?: string | null;
    /** Superseded Attempts for this scoring slot (oldest first). */
    previous?: Array<{
      run_id?: string | null;
      status?: string | null;
      score?: number | null;
      attempt_index?: number | null;
      started_at?: string | null;
      replaced_at?: string | null;
    }>;
  }>;
  agent_label?: string;
  model_label?: string;
  config_fingerprint?: string;
  config_homogeneous?: boolean;
  actors_summary?: Array<Record<string, string>>;
  /** Secret-free job binding for rehydrate / re-run. */
  job_overlay?: JobOverlay;
  /** Secret-free marketplace plugins used by this job. */
  plugins?: SuitePluginRef[];
  exit_code?: number | null;
  created_at?: number | string;
  note?: string;
  uploaded_by?: string;
  /** Stored at upload; complete != suite PASS. */
  complete?: boolean;
  bound_kind?: "release" | "draft" | "unknown" | string;
  task_set_digest?: string;
  /** Dataset-org listing approval; public != listed. */
  board_listed?: boolean;
  /** Official public board only; derived from consented published agent_ref. */
  agent_refs?: AgentRefLink[];
};

export type AttemptMeta = {
  run_id: string;
  dataset_id?: string;
  dataset_version?: string;
  task_id?: string;
  status?: string;
  visibility?: string;
  blob_digest?: string;
  size?: number;
  created_at?: number | string;
  uploaded_by?: string;
  suite_run_id?: string;
  lock_digest?: string;
  environment?: string;
  agent_label?: string;
  model_label?: string;
  score?: number | null;
  error?: string | { phase?: string | null; title?: string; message?: string } | null;
  limit?: string | null;
  fork?: {
    parent_attempt_id?: string;
    checkpoint_seq?: number | null;
    source_model?: string;
    continuation_model?: string;
  } | null;
  replay?: {
    parent_attempt_id: string;
    status?: string | null;
    field?: string | null;
    ordinal?: number | null;
    artifact_id?: string | null;
    first_divergence?: {
      field?: string | null;
      ordinal?: number | null;
      artifact_id?: string | null;
    } | null;
  } | null;
};

export type SnapshotShare = {
  token: string;
  path: string;
  kind: string;
  mode?: "static" | "live" | string;
  suite_run_id: string;
  dataset_id?: string;
  dataset_version?: string;
  status?: string;
  updated_at?: number;
  pass_rate?: number | null;
  mean_score?: number | null;
  metrics?: Record<string, unknown>;
  progress?: {
    done?: number | null;
    total?: number | null;
    status?: string;
    running?: number;
  };
  task_refs?: SuiteRow["task_refs"];
  agent_label?: string;
  model_label?: string;
  job_overlay?: SuiteRow["job_overlay"];
  actors_summary?: SuiteRow["actors_summary"];
  exit_code?: number;
  note?: string;
};

function resultPath(kind: "attempt" | "suite", resultId: string): string {
  const kindPath = kind === "attempt" ? "attempts" : "suites";
  return `/v1/results/${kindPath}/${encodeURIComponent(resultId)}`;
}

function sharePath(token: string, rest = ""): string {
  return `/v1/shares/${encodeURIComponent(token)}${rest}`;
}

export async function listAttempts(
  datasetId: string | null,
  token: string | null,
  opts?: { taskId?: string; standalone?: boolean },
): Promise<AttemptMeta[]> {
  const q = new URLSearchParams();
  if (datasetId) q.set("dataset_id", datasetId);
  if (opts?.taskId) q.set("task_id", opts.taskId);
  if (opts?.standalone) q.set("standalone", "1");
  const path = q.toString()
    ? `/v1/results/attempts?${q.toString()}`
    : "/v1/results/attempts";
  const data = await requestJson<{ items?: AttemptMeta[] }>(path, { token });
  return Array.isArray(data.items) ? data.items : [];
}

export async function listSuites(
  datasetId: string | null,
  token: string | null,
  opts?: {
    board?: boolean;
    uploadedBy?: string;
    taskId?: string;
    limit?: number;
    offset?: number;
  },
): Promise<SuiteRow[]> {
  const q = new URLSearchParams();
  if (datasetId) q.set("dataset_id", datasetId);
  if (opts?.board) q.set("board", "1");
  if (opts?.uploadedBy) q.set("uploaded_by", opts.uploadedBy);
  if (opts?.taskId) q.set("task_id", opts.taskId);
  if (opts?.limit != null) q.set("limit", String(opts.limit));
  if (opts?.offset != null) q.set("offset", String(opts.offset));
  const path = q.toString()
    ? `/v1/results/suites?${q.toString()}`
    : "/v1/results/suites";
  const data = await requestJson<{ items?: SuiteRow[] }>(path, { token });
  return Array.isArray(data.items) ? data.items : [];
}

export async function getSuite(
  suiteRunId: string,
  token: string | null,
): Promise<SuiteRow> {
  return requestJson(`/v1/results/suites/${encodeURIComponent(suiteRunId)}`, {
    token,
  });
}

export async function getAttempt(
  runId: string,
  token: string | null,
): Promise<AttemptMeta> {
  return requestJson(`/v1/results/attempts/${encodeURIComponent(runId)}`, {
    token,
  });
}

export async function listAttemptFiles(
  runId: string,
  token: string | null,
): Promise<{ run_id: string; items: FileItem[]; digest?: string }> {
  return requestJson(
    `/v1/results/attempts/${encodeURIComponent(runId)}/files`,
    { token },
  );
}

export async function getAttemptFile(
  runId: string,
  filePath: string,
  token: string | null,
): Promise<FileContent> {
  return requestJson(
    `/v1/results/attempts/${encodeURIComponent(runId)}/files/${encodeFilePath(filePath)}`,
    { token },
  );
}

/** Anonymous read. Do not send a Hub session. */
export function getSnapshotShare(token: string): Promise<SnapshotShare> {
  return requestJson(sharePath(token));
}

export function getSnapshotAttempt(
  token: string,
  runId: string,
): Promise<AttemptMeta> {
  return requestJson(
    sharePath(token, `/attempts/${encodeURIComponent(runId)}`),
  );
}

export function listSnapshotAttemptFiles(
  token: string,
  runId: string,
): Promise<{ run_id: string; items: FileItem[]; digest?: string }> {
  return requestJson(
    sharePath(token, `/attempts/${encodeURIComponent(runId)}/files`),
  );
}

export function getSnapshotAttemptFile(
  token: string,
  runId: string,
  filePath: string,
): Promise<FileContent> {
  return requestJson(
    sharePath(token, `/attempts/${encodeURIComponent(runId)}/files/${encodeFilePath(filePath)}`),
  );
}

export async function listResultShares(
  kind: "attempt" | "suite",
  resultId: string,
  token: string | null,
): Promise<ResultShare[]> {
  const data = await requestJson<{ items?: ResultShare[] }>(
    `${resultPath(kind, resultId)}/shares`,
    { token },
  );
  return Array.isArray(data.items) ? data.items : [];
}

export async function addResultShare(
  kind: "attempt" | "suite",
  resultId: string,
  target: { type: "org" | "user"; id: string },
  token: string | null,
): Promise<ResultShare> {
  return requestJson(`${resultPath(kind, resultId)}/shares`, {
    token,
    method: "POST",
    body: { target_type: target.type, target_id: target.id },
  });
}

export async function removeResultShare(
  kind: "attempt" | "suite",
  resultId: string,
  target: { type: "org" | "user"; id: string },
  token: string | null,
): Promise<{ ok: boolean }> {
  return requestJson(`${resultPath(kind, resultId)}/shares`, {
    token,
    method: "DELETE",
    body: { target_type: target.type, target_id: target.id },
  });
}

export async function setResultVisibility(
  kind: "attempt" | "suite",
  resultId: string,
  visibility: "public" | "private",
  token: string | null,
): Promise<{ visibility?: string }> {
  return requestJson(resultPath(kind, resultId), {
    token,
    method: "PATCH",
    body: { visibility },
  });
}

export async function deleteResult(
  kind: "attempt" | "suite",
  resultId: string,
  token: string | null,
  opts?: { withAttempts?: boolean },
): Promise<{ ok?: boolean }> {
  const extra =
    kind === "suite" && opts?.withAttempts ? "?with_attempts=1" : "";
  return requestJson(`${resultPath(kind, resultId)}${extra}`, {
    token,
    method: "DELETE",
  });
}

/**
 * Suite rows store the local plugin.yaml id (`nooa`). Marketplace routes use
 * the Registry package id (`my-lab/nooa`). Map when a catalog is available.
 */
export function resolveMarketplacePluginId(
  pluginId: string,
  catalog: PackageRelease[],
  preferredOrgId?: string | null,
): string {
  const id = pluginId.trim();
  if (!id) return id;
  if (catalog.some((p) => p.dataset_id === id)) return id;

  const previewHits = catalog.filter((p) => p.plugin_preview?.plugin_id === id);
  const suffixHits = catalog.filter((p) => {
    const db = p.dataset_id;
    return db === id || db.endsWith(`/${id}`);
  });

  const pick = (rows: PackageRelease[]): PackageRelease | undefined => {
    if (!rows.length) return undefined;
    if (preferredOrgId) {
      const org = preferredOrgId;
      const hit = rows.find(
        (p) => p.org_id === org || p.dataset_id.startsWith(`${org}/`),
      );
      if (hit) return hit;
    }
    return rows[0];
  };

  return (
    pick(previewHits)?.dataset_id ?? pick(suffixHits)?.dataset_id ?? id
  );
}

/** Marketplace plugins for a suite row (stored list, extensions, environment, executor). */
export function pluginsUsedBySuite(
  suite: SuiteRow,
  catalog: PackageRelease[] = [],
  preferredOrgId?: string | null,
): SuitePluginRef[] {
  const stored = Array.isArray(suite.plugins) ? suite.plugins : [];
  const fromStore: SuitePluginRef[] = [];
  const seen = new Set<string>();
  for (const raw of stored) {
    const id = String(raw?.plugin_id || "").trim();
    const key = id.toLowerCase();
    if (!id || seen.has(key) || key === "default") {
      continue;
    }
    seen.add(key);
    const marketplaceId = resolveMarketplacePluginId(
      id,
      catalog,
      preferredOrgId,
    );
    const version = String(raw.version || "").trim();
    fromStore.push(
      version
        ? { plugin_id: marketplaceId, version }
        : { plugin_id: marketplaceId },
    );
  }
  const profiles = overlayAgentProfiles(suite.job_overlay);
  for (const raw of Object.values(profiles)) {
    const rows = raw?.extensions;
    if (!Array.isArray(rows)) continue;
    for (const row of rows) {
      const id = String(row?.plugin || "").trim();
      const key = id.toLowerCase();
      if (!id || seen.has(key) || key === "default") {
        continue;
      }
      seen.add(key);
      fromStore.push({
        plugin_id: resolveMarketplacePluginId(id, catalog, preferredOrgId),
      });
    }
  }
  const env = environmentFromOverlay(suite.job_overlay);
  if (env) {
    const key = env.toLowerCase();
    if (!seen.has(key) && key !== "default") {
      seen.add(key);
      fromStore.push({
        plugin_id: resolveMarketplacePluginId(env, catalog, preferredOrgId),
      });
    }
  }
  for (const raw of Object.values(profiles)) {
    const exec = String(raw?.executor || "").trim();
    const key = exec.toLowerCase();
    if (!exec || seen.has(key) || key === "default") {
      continue;
    }
    seen.add(key);
    fromStore.push({
      plugin_id: resolveMarketplacePluginId(exec, catalog, preferredOrgId),
    });
  }
  return fromStore;
}
