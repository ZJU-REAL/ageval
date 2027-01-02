/** Package (dataset, plugin, agent) catalog, versions, files, tasks, and mutations. */

import type {
  AgentPerformance,
  AgentPreview,
  PerformanceCollect,
} from "./agents";
import {
  digestPath,
  encodeFilePath,
  packageIdPath,
  requestJson,
  type FileContent,
  type FileItem,
} from "./client";
import { parsePublishedAgentRef } from "./overlays";

type DeclaredSlot = {
  id: string;
  kind: "exclusive" | "chain";
  entry?: string;
  priority?: number;
  level?: number;
};

export type PluginPreview = {
  plugin_id?: string;
  version?: string;
  format?: string;
  description?: string | null;
  slots?: {
    exclusive?: string[];
    chain?: string[];
  };
  declared?: DeclaredSlot[];
  files?: string[];
};

export type SuitePluginRef = {
  plugin_id: string;
  version?: string;
};

export type PackageRelease = {
  dataset_id: string;
  version: string;
  visibility: string;
  package_digest: string;
  blob_digest: string;
  size: number;
  /** Dataset member task count from the package task summary. */
  task_count?: number;
  /** Dataset root manifest description (`ageval.dataset/1` /description). */
  description?: string;
  media_type?: string;
  /** Registry package_kind: dataset | plugin | agent. */
  package_kind?: "dataset" | "plugin" | "agent" | string;
  created_at?: number;
  org_id?: string;
  /** First-party contrib overlay (not an upload). */
  builtin?: boolean;
  /** Catalog copy for builtin rows (e.g. `uv sync --extra e2b`). */
  host_requires?: string[];
  /** Registry marketplace display: upload org is on the official-org allowlist. */
  official?: boolean;
  /** Present on by-digest / version get for plugins. */
  plugin_preview?: PluginPreview;
  /** Present on by-digest / version get for agents. */
  agent_preview?: AgentPreview;
  /** Draft slot (entitled callers only). */
  is_draft?: boolean;
  slot?: string;
  uploaded_by?: string;
  /** Owner-set marketplace title; id stays dataset_id. */
  display_name?: string;
  /** Closed-catalog mark; omit means GitHub avatar (icon_github or uploader). */
  icon_key?: string;
  /** GitHub login override for the entity mark. */
  icon_github?: string;
  /** Marketplace observation: successful content GETs for this package id. */
  download_count?: number;
  /** Marketplace observation: signed-in users who favorited this package id. */
  favorite_count?: number;
  /** True when the current caller has favorited this package. */
  favorited?: boolean;
  /** Git-sourced version registered without upload. */
  source_only?: boolean;
  git_url?: string;
  commit?: string;
  eval_digest?: string;
  subdir?: string;
  source_available?: boolean;
  /** Declared dataset prepare script (root-relative), when present. */
  prepare?: string;
  has_prepare?: boolean;
  /** Declarative assets pinned by the manifest (contents not uploaded). */
  assets?: Array<{ path: string; sha256: string }>;
};

export const TASK_PAGE_SIZE = 20;

export type PackageTaskRow = {
  task_id: string;
  has_readme: boolean;
  job_count?: number;
  last_status?: string | null;
  last_score?: number | null;
};

type PackageTaskPage = {
  items: PackageTaskRow[];
  total: number;
  limit: number;
  offset: number;
  has_shared: boolean;
  overlay_prefixes: string[];
};

export function isDraftRelease(row: PackageRelease): boolean {
  return Boolean(row.is_draft || row.slot === "draft" || row.version === "draft");
}

export function isBuiltinPackage(row: PackageRelease | null | undefined): boolean {
  return Boolean(row?.builtin);
}

export function versionLabel(row: PackageRelease): string {
  return isDraftRelease(row) ? "draft" : `v${row.version}`;
}

export function isPluginPackage(row: PackageRelease): boolean {
  return row.package_kind === "plugin";
}

export function isDatasetPackage(row: PackageRelease): boolean {
  return row.package_kind === "dataset";
}

/** Prefer latest release; fall back to draft when that is the only slot. */
export function pickPackageVersion(
  versions: PackageRelease[],
  requested?: string | null,
): PackageRelease | null {
  if (!versions.length) return null;
  if (requested) {
    const hit = versions.find((v) => v.version === requested);
    if (hit) return hit;
  }
  const releases = versions.filter((v) => !isDraftRelease(v));
  const pool = releases.length ? releases : versions;
  return [...pool].sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0))[0];
}

/** One catalog row per dataset_id. Draft is never preferred over a release. */
export function latestPackageByDataset(
  items: PackageRelease[],
): PackageRelease[] {
  const byId = new Map<string, PackageRelease[]>();
  for (const row of items) {
    const list = byId.get(row.dataset_id) ?? [];
    list.push(row);
    byId.set(row.dataset_id, list);
  }
  const out: PackageRelease[] = [];
  for (const rows of byId.values()) {
    const picked = pickPackageVersion(rows);
    if (picked) out.push(picked);
  }
  return out.sort((a, b) => a.dataset_id.localeCompare(b.dataset_id));
}

export async function listPackages(
  token: string | null,
  opts?: {
    packageKind?: "dataset" | "plugin" | "agent";
    mine?: boolean;
    favorited?: boolean;
    orgs?: boolean;
    visibility?: "public" | "private";
  },
): Promise<PackageRelease[]> {
  const q = new URLSearchParams();
  if (opts?.packageKind) q.set("package_kind", opts.packageKind);
  if (opts?.mine) q.set("mine", "1");
  if (opts?.favorited) q.set("favorited", "1");
  if (opts?.orgs) q.set("orgs", "1");
  if (opts?.visibility) q.set("visibility", opts.visibility);
  const path = q.toString() ? `/v1/packages?${q.toString()}` : "/v1/packages";
  const data = await requestJson<{ items?: PackageRelease[] }>(path, { token });
  return Array.isArray(data.items) ? data.items : [];
}

export async function setPackageFavorite(
  packageId: string,
  favorited: boolean,
  token: string | null,
): Promise<{
  dataset_id: string;
  favorite_count: number;
  favorited: boolean;
}> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}/favorite`, {
    token,
    method: favorited ? "POST" : "DELETE",
  });
}

export async function listPackageVersionsWithPerformances(
  datasetId: string,
  token: string | null,
  opts?: { packageKind?: "dataset" | "plugin" | "agent" },
): Promise<{
  items: PackageRelease[];
  performances: AgentPerformance[];
  performanceCollect: PerformanceCollect | null;
}> {
  const id = packageIdPath(datasetId);
  const q = new URLSearchParams();
  if (opts?.packageKind) q.set("package_kind", opts.packageKind);
  const path = q.toString() ? `/v1/packages/${id}?${q.toString()}` : `/v1/packages/${id}`;
  const data = await requestJson<{
    items?: PackageRelease[];
    performances?: AgentPerformance[];
    performance_collect?: PerformanceCollect;
  }>(path, { token });
  const collect = data.performance_collect;
  return {
    items: Array.isArray(data.items) ? data.items : [],
    performances: Array.isArray(data.performances) ? data.performances : [],
    performanceCollect:
      collect &&
      (collect.mode === "off" ||
        collect.mode === "official" ||
        collect.mode === "official_and_personal")
        ? { mode: collect.mode, can_edit: Boolean(collect.can_edit) }
        : null,
  };
}

export async function listPackageVersions(
  datasetId: string,
  token: string | null,
): Promise<PackageRelease[]> {
  return (await listPackageVersionsWithPerformances(datasetId, token)).items;
}

/** Package meta by digest (includes plugin_preview for ageval.plugin/1). */
export async function getPackageByDigest(
  packageId: string,
  digest: string,
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(
    `/v1/packages/${packageIdPath(packageId)}/by-digest/${digestPath(digest)}`,
    { token },
  );
}

/** Full package digest for a published agent_ref (short digest prefix-matched). */
export async function resolveAgentPackageDigest(
  ref: string,
  token: string | null,
): Promise<{ packageId: string; digest: string } | null> {
  const parsed = parsePublishedAgentRef(ref);
  if (!parsed) return null;
  const versions = await listPackageVersions(parsed.packageId, token);
  const match =
    versions.find((row) => {
      if (row.version !== parsed.version) return false;
      if (!parsed.digest12) return true;
      const hex = (row.package_digest || "").replace(/^sha256:/, "");
      return hex.startsWith(parsed.digest12);
    }) ?? versions.find((row) => row.version === parsed.version);
  if (!match?.package_digest) return null;
  return { packageId: parsed.packageId, digest: match.package_digest };
}

export async function listPackageFiles(
  datasetId: string,
  digest: string,
  token: string | null,
): Promise<{ items: FileItem[]; digest: string; version?: string }> {
  return requestJson(
    `/v1/packages/${packageIdPath(datasetId)}/by-digest/${digestPath(digest)}/files`,
    { token },
  );
}

async function fetchPackageTasks(
  path: string,
  token: string | null,
  opts?: { limit?: number; offset?: number; q?: string },
): Promise<PackageTaskPage> {
  const q = new URLSearchParams();
  q.set("limit", String(opts?.limit ?? TASK_PAGE_SIZE));
  q.set("offset", String(opts?.offset ?? 0));
  const query = (opts?.q || "").trim();
  if (query) q.set("q", query);
  const data = await requestJson<Partial<PackageTaskPage>>(
    `${path}?${q.toString()}`,
    { token },
  );
  return {
    items: Array.isArray(data.items) ? data.items : [],
    total: typeof data.total === "number" ? data.total : 0,
    limit: typeof data.limit === "number" ? data.limit : TASK_PAGE_SIZE,
    offset: typeof data.offset === "number" ? data.offset : 0,
    has_shared: Boolean(data.has_shared),
    overlay_prefixes: Array.isArray(data.overlay_prefixes)
      ? data.overlay_prefixes.filter(
          (item): item is string => typeof item === "string",
        )
      : [],
  };
}

export async function listPackageTasks(
  datasetId: string,
  digest: string,
  token: string | null,
  opts?: { limit?: number; offset?: number; q?: string },
): Promise<PackageTaskPage> {
  return fetchPackageTasks(
    `/v1/packages/${packageIdPath(datasetId)}/by-digest/${digestPath(digest)}/tasks`,
    token,
    opts,
  );
}

export async function listPackageTasksByVersion(
  datasetId: string,
  version: string,
  token: string | null,
  opts?: { limit?: number; offset?: number; q?: string },
): Promise<PackageTaskPage> {
  return fetchPackageTasks(
    `/v1/packages/${packageIdPath(datasetId)}/versions/${encodeURIComponent(version)}/tasks`,
    token,
    opts,
  );
}

export async function checkPackageSource(
  datasetId: string,
  version: string,
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(
    `/v1/packages/${packageIdPath(datasetId)}/versions/${encodeURIComponent(version)}/source-check`,
    { token, method: "POST" },
  );
}

export async function listBuiltinPackageFiles(
  datasetId: string,
  token: string | null,
  opts?: { packageKind?: "plugin" | "agent" },
): Promise<{ items: FileItem[] }> {
  const q = new URLSearchParams();
  if (opts?.packageKind) q.set("package_kind", opts.packageKind);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return requestJson(`/v1/packages/${packageIdPath(datasetId)}/files${suffix}`, {
    token,
  });
}

export async function getPackageFile(
  datasetId: string,
  digest: string,
  filePath: string,
  token: string | null,
): Promise<FileContent> {
  return requestJson(
    `/v1/packages/${packageIdPath(datasetId)}/by-digest/${digestPath(digest)}/files/${encodeFilePath(filePath)}`,
    { token },
  );
}

export async function getBuiltinPackageFile(
  datasetId: string,
  filePath: string,
  token: string | null,
  opts?: { packageKind?: "plugin" | "agent" },
): Promise<FileContent> {
  const q = new URLSearchParams();
  if (opts?.packageKind) q.set("package_kind", opts.packageKind);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return requestJson(
    `/v1/packages/${packageIdPath(datasetId)}/files/${encodeFilePath(filePath)}${suffix}`,
    { token },
  );
}

export async function updatePackageDisplayName(
  packageId: string,
  displayName: string,
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}`, {
    token,
    method: "PATCH",
    body: { display_name: displayName },
  });
}

export async function updatePackageDescription(
  packageId: string,
  description: string,
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}`, {
    token,
    method: "PATCH",
    body: { description },
  });
}

export async function updatePackageIcon(
  packageId: string,
  body: { icon_key: string; icon_github: string },
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}`, {
    token,
    method: "PATCH",
    body,
  });
}

export async function setPackageVisibility(
  packageId: string,
  version: string,
  visibility: "public" | "private",
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(
    `/v1/packages/${packageIdPath(packageId)}/versions/${encodeURIComponent(version)}`,
    { token, method: "PATCH", body: { visibility } },
  );
}

export async function deletePackageRelease(
  packageId: string,
  version: string,
  token: string | null,
): Promise<{ ok?: boolean }> {
  return requestJson(
    `/v1/packages/${packageIdPath(packageId)}/versions/${encodeURIComponent(version)}`,
    { token, method: "DELETE" },
  );
}

export async function releasePackageDraft(
  packageId: string,
  body: {
    visibility?: "public" | "private";
    version?: string;
    replace?: boolean;
  },
  token: string | null,
): Promise<PackageRelease> {
  return requestJson(`/v1/packages/${packageIdPath(packageId)}/release`, {
    token,
    method: "POST",
    body,
  });
}
