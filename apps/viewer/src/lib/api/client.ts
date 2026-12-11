export type { TreeEntry } from "@ageval/shared/lib/trial-types";

export type Breadcrumb = { label: string; href: string | null };

let datasetQueryKey: string | null = null;

/** Jobs requests include this directory key when more than one dataset is open. */
export function setDatasetQuery(key: string | null): void {
  const text = (key || "").trim();
  datasetQueryKey = text || null;
}

function withDataset(path: string): string {
  if (!datasetQueryKey || !path.startsWith("/api/jobs")) return path;
  const [base, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  if (!params.has("dataset")) params.set("dataset", datasetQueryKey);
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

export async function requestJson<T>(
  path: string,
  options?: {
    method?: "GET" | "POST" | "DELETE";
    body?: unknown;
  },
): Promise<T> {
  const hasBody = options?.body !== undefined;
  const res = await fetch(withDataset(path), {
    method: options?.method ?? "GET",
    headers: {
      Accept: "application/json",
      ...(hasBody ? { "Content-Type": "application/json" } : {}),
    },
    body: hasBody ? JSON.stringify(options?.body) : undefined,
  });
  const data = (await res.json().catch(() => ({}))) as {
    error?: string;
    message?: string;
  } & T;
  if (!res.ok) {
    throw new Error(data.message || data.error || `HTTP ${res.status}`);
  }
  return data as T;
}

export function getJson<T>(path: string): Promise<T> {
  return requestJson<T>(path);
}
