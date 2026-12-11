import { getJson, type TreeEntry } from "./client";

export type DatasetItem = {
  key: string;
  dataset_id: string;
  version: string;
  description?: string | null;
  task_count: number;
  label: string;
};

export type ViewSession = {
  ok: boolean;
  mode: string;
  landing: "jobs" | "datasets" | string;
  dataset_count: number;
  datasets: DatasetItem[];
};

export type CatalogItem = {
  source: "builtin" | "installed" | string;
  id: string;
  version: string;
  label: string;
  description?: string | null;
  read_only?: boolean;
};

export type PackageDetail = {
  ok: boolean;
  kind: string;
  source: string;
  id: string;
  version: string;
  label: string;
  description?: string | null;
  readme?: string | null;
  manifest?: string | null;
  profiles?: string | null;
  read_only?: boolean;
  declared?: {
    id: string;
    kind: "exclusive" | "chain";
    entry?: string;
    priority?: number;
  }[];
};

export type PackageFile = {
  ok: boolean;
  path: string;
  name: string;
  size: number;
  encoding: string;
  truncated?: boolean;
  content?: string | null;
  note?: string | null;
};

export function fetchSession() {
  return getJson<ViewSession>("/api/session");
}

export function fetchDataset(key: string) {
  return getJson<PackageDetail>(`/api/datasets/${encodeURIComponent(key)}`);
}

export function fetchDatasetTree(key: string) {
  return getJson<{ ok: boolean; entries: TreeEntry[] }>(
    `/api/datasets/${encodeURIComponent(key)}/tree`,
  );
}

export function fetchDatasetFile(key: string, path: string) {
  const q = new URLSearchParams({ path });
  return getJson<PackageFile>(
    `/api/datasets/${encodeURIComponent(key)}/file?${q}`,
  );
}

function catalogQuery(source: string, id: string, version: string, path?: string) {
  const q = new URLSearchParams({ source, id, version });
  if (path) q.set("path", path);
  return q.toString();
}

export function fetchPlugins() {
  return getJson<{ ok: boolean; items: CatalogItem[] }>("/api/plugins");
}

export function fetchPlugin(source: string, id: string, version: string) {
  return getJson<PackageDetail>(`/api/plugins/package?${catalogQuery(source, id, version)}`);
}

export function fetchPluginTree(source: string, id: string, version: string) {
  return getJson<{ ok: boolean; entries: TreeEntry[] }>(
    `/api/plugins/tree?${catalogQuery(source, id, version)}`,
  );
}

export function fetchPluginFile(source: string, id: string, version: string, path: string) {
  return getJson<PackageFile>(
    `/api/plugins/file?${catalogQuery(source, id, version, path)}`,
  );
}

export function fetchAgents() {
  return getJson<{ ok: boolean; items: CatalogItem[] }>("/api/agents");
}

export function fetchAgent(source: string, id: string, version: string) {
  return getJson<PackageDetail>(`/api/agents/package?${catalogQuery(source, id, version)}`);
}

export function fetchAgentTree(source: string, id: string, version: string) {
  return getJson<{ ok: boolean; entries: TreeEntry[] }>(
    `/api/agents/tree?${catalogQuery(source, id, version)}`,
  );
}

export function fetchAgentFile(source: string, id: string, version: string, path: string) {
  return getJson<PackageFile>(
    `/api/agents/file?${catalogQuery(source, id, version, path)}`,
  );
}
