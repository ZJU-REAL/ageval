/** Agent preview, performance records, and performance-collect APIs. */

import { packageIdPath, requestJson } from "./client";

export type AgentPreview = {
  agent_id?: string;
  version?: string;
  format?: string;
  label?: string | null;
  description?: string | null;
  tags?: string[];
  /** Secret-free job binding: executor/model/options/extensions. */
  binding?: Record<string, unknown>;
  files?: string[];
};

export type AgentRefLink = {
  role: string;
  package_id: string;
};

export type RuntimeTeammate = {
  role: string;
  executor: string;
  entry: string;
  display_name: string;
};

export type AgentPerformance = {
  package_id: string;
  agent_version: string;
  dataset_id: string;
  dataset_version?: string;
  package_digest?: string;
  suite_run_id: string;
  role: string;
  model: string;
  canonical_model?: string;
  pass_rate?: number | null;
  mean_score?: number | null;
  metrics?: Record<string, unknown>;
  uploaded_by?: string;
  created_at?: number;
  teammates?: RuntimeTeammate[];
  overlays?: string[];
  agent_ref?: string;
};

export type PerformanceCollectMode = "off" | "official" | "official_and_personal";

export type PerformanceCollect = {
  mode: PerformanceCollectMode;
  can_edit: boolean;
};

export function uniqueAgentRefs(refs: AgentRefLink[] | undefined): AgentRefLink[] {
  if (!refs?.length) return [];
  const seen = new Set<string>();
  const out: AgentRefLink[] = [];
  for (const ref of refs) {
    const id = (ref.package_id || "").trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push(ref);
  }
  return out;
}

export async function listPerformances(
  token: string | null,
): Promise<AgentPerformance[]> {
  const data = await requestJson<{ items?: AgentPerformance[] }>(
    "/v1/results/performances",
    { token },
  );
  return Array.isArray(data.items) ? data.items : [];
}

export async function setPerformanceCollect(
  packageId: string,
  mode: PerformanceCollectMode,
  token: string | null,
): Promise<PerformanceCollect> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}/performance-collect`, {
    token,
    method: "PATCH",
    body: { mode },
  });
}

export async function detachPerformance(
  packageId: string,
  body: { suite_run_id: string; role: string },
  token: string | null,
): Promise<{ ok?: boolean; suite_run_id?: string; role?: string }> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}/performance-detach`, {
    token,
    method: "POST",
    body,
  });
}
