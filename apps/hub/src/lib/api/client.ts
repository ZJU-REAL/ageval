/** Shared HTTP client, path encoding, and archive file helpers for Hub Registry API. */

export type FileItem = {
  path: string;
  type: "file" | "dir" | string;
  size: number;
};

export type TreeEntry = {
  path: string;
  name: string;
  type?: string;
  size?: number;
};

export type FileContent = {
  path: string;
  size: number;
  encoding: "utf-8" | "base64" | string;
  content: string;
  truncated?: boolean;
};

export class RegistryHttpError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function registryBase(): string {
  const raw = import.meta.env.VITE_REGISTRY_URL as string | undefined;
  if (raw && raw.trim()) return raw.replace(/\/$/, "");
  // Dev: same-origin -> Vite proxy to Registry.
  return "";
}

function authHeaders(token: string | null): HeadersInit {
  const h: Record<string, string> = { Accept: "application/json" };
  if (token) h.Authorization = `Bearer ${token}`;
  return h;
}

export async function requestJson<T>(
  path: string,
  opts: { token?: string | null; method?: string; body?: unknown } = {},
): Promise<T> {
  const url = `${registryBase()}${path}`;
  const res = await fetch(url, {
    method: opts.method || "GET",
    headers: {
      ...authHeaders(opts.token ?? null),
      ...(opts.body ? { "Content-Type": "application/json" } : {}),
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { message: text };
  }
  if (!res.ok) {
    const obj = data as { error?: string; message?: string };
    throw new RegistryHttpError(
      res.status,
      String(obj.error || "http_error"),
      String(obj.message || res.statusText || "request failed"),
    );
  }
  return data as T;
}

export function encodeDatasetId(id: string): string {
  return encodeURIComponent(id);
}

export function decodeDatasetId(param: string): string {
  return decodeURIComponent(param);
}

export function packageIdPath(datasetId: string): string {
  return datasetId.split("/").map(encodeURIComponent).join("/");
}

/** Keep `sha256:` colon unescaped (matches Registry path regex). */
export function digestPath(digest: string): string {
  if (digest.startsWith("sha256:")) {
    return `sha256:${encodeURIComponent(digest.slice("sha256:".length))}`;
  }
  return encodeURIComponent(digest);
}

export function encodeFilePath(filePath: string): string {
  return filePath
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

/** Hub plugin/package id is `org/name`. Display edits only the name leaf. */
export function splitPackageId(id: string): { org: string | null; name: string } {
  const slash = id.indexOf("/");
  if (slash <= 0 || slash === id.length - 1) return { org: null, name: id };
  return { org: id.slice(0, slash), name: id.slice(slash + 1) };
}

export function packageDisplayTitle(id: string, displayName?: string | null): string {
  const { org, name } = splitPackageId(id);
  const leaf = (displayName || "").trim() || name;
  return org ? `${org}/${leaf}` : leaf;
}

export function taskIdsFromFiles(items: FileItem[]): string[] {
  const ids = new Set<string>();
  for (const item of items) {
    const m = item.path.match(/^tasks\/([^/]+)/);
    if (m?.[1]) ids.add(m[1]);
  }
  return Array.from(ids).sort();
}

/** True when package digest listing includes Dataset-level shared/. */
export function hasSharedFiles(items: FileItem[]): boolean {
  return items.some(
    (i) => i.path === "shared" || i.path.startsWith("shared/"),
  );
}

export function decodeFileContent(file: FileContent): string {
  if (file.encoding === "base64") {
    try {
      const bin = atob(file.content);
      const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
      return new TextDecoder("utf-8", { fatal: false }).decode(bytes);
    } catch {
      return "[binary content]";
    }
  }
  return file.content;
}
