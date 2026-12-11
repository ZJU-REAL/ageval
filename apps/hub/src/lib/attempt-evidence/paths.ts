/** Archive path mapping, tab availability, and file tree scoping for uploaded Attempts. */

import type { TreeEntry } from "@ageval/shared/lib/trial-types";
import {
  FIRST_TAB_ORDER,
  normalizeTabId,
  TAB_ORDER,
  TREE_SCOPES,
  type TabId,
} from "@ageval/shared/components/trial/tabs";

export const OBSERVATION_REL = "evaluation/observation.jsonl";
export const CHECKS_REL = "evaluation/checks.json";

export function runRootPrefix(runId: string): string {
  return `.ageval/runs/${runId}`;
}

/** Map archive path to path relative to run root (or null if outside). */
export function toRelPath(archivePath: string, runId: string): string | null {
  const prefix = `${runRootPrefix(runId)}/`;
  const root = runRootPrefix(runId);
  if (archivePath === root) return "";
  if (archivePath.startsWith(prefix)) return archivePath.slice(prefix.length);
  return null;
}

export function toArchivePath(relPath: string, runId: string): string {
  const clean = relPath.replace(/^\/+/, "");
  return clean ? `${runRootPrefix(runId)}/${clean}` : runRootPrefix(runId);
}

export function fileName(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

export function hasAnyUnder(relPaths: string[], dir: string): boolean {
  const d = dir.replace(/\/$/, "");
  return relPaths.some((p) => p === d || p.startsWith(d + "/"));
}

/** Attempt-root record-phase file, then any per-invocation copies. */
export function trajectoryRelPaths(relFiles: string[]): string[] {
  if (relFiles.includes("trajectory.jsonl")) return ["trajectory.jsonl"];
  return relFiles
    .filter(
      (p) =>
        p.startsWith("agent/invocations/") && p.endsWith("/trajectory.jsonl"),
    )
    .sort();
}

export function invDirFromTrajPath(rel: string): string | null {
  const m = rel.match(/^agent\/invocations\/([^/]+)\/trajectory\.jsonl$/);
  return m ? m[1] : null;
}

/** Same rules as `ageval.viewer.trials.surface._available_tabs`. */
export function availableTabsFromPaths(relFiles: string[]): TabId[] {
  const tabs: string[] = [];
  if (trajectoryRelPaths(relFiles).length) tabs.push("trajectory");
  if (hasAnyUnder(relFiles, "agent")) tabs.push("agent");
  if (
    hasAnyUnder(relFiles, "evaluation") ||
    hasAnyUnder(relFiles, "eval_staging") ||
    relFiles.includes("result.json")
  ) {
    tabs.push("verifier");
  }
  if (
    hasAnyUnder(relFiles, "harness") ||
    hasAnyUnder(relFiles, "artifacts") ||
    hasAnyUnder(relFiles, "agent/artifacts")
  ) {
    tabs.push("artifacts");
  }
  if (relFiles.includes("lock.json")) tabs.push("lock");
  if (
    relFiles.includes("effects.jsonl") ||
    relFiles.includes("cleanup.json") ||
    relFiles.includes("summary.json") ||
    relFiles.includes("agent.json") ||
    relFiles.includes("harness.json")
  ) {
    tabs.push("runtime");
  }
  const normalized = tabs.map(normalizeTabId);
  return TAB_ORDER.filter((t) => normalized.includes(t));
}

export function firstTab(tabs: TabId[]): TabId | null {
  return FIRST_TAB_ORDER.find((t) => tabs.includes(t)) || tabs[0] || null;
}

export function scopeForTab(tab: TabId): string | null {
  return TREE_SCOPES[tab] ?? null;
}

export function treeEntriesForScope(
  relFiles: Array<{ path: string; size?: number }>,
  scope: string,
  invProfileByDir?: Map<string, string | null>,
): {
  entries: TreeEntry[];
  groups: Array<{ key: string; profile_id?: string | null; label?: string }> | null;
} {
  const scopeNorm = (scope || "root").toLowerCase();
  const asEntry = (
    rel: string,
    size?: number,
    extra?: Partial<TreeEntry>,
  ): TreeEntry => ({
    path: rel,
    name: fileName(rel),
    type: "file",
    size: size ?? null,
    ...extra,
  });

  if (scopeNorm === "lock") {
    const hit = relFiles.find((f) => f.path === "lock.json");
    return {
      entries: hit ? [asEntry(hit.path, hit.size)] : [],
      groups: null,
    };
  }

  if (scopeNorm === "runtime" || scopeNorm === "log") {
    const names = [
      "effects.jsonl",
      "cleanup.json",
      "summary.json",
      "agent.json",
      "harness.json",
    ];
    return {
      entries: names
        .map((n) => relFiles.find((f) => f.path === n))
        .filter((f): f is { path: string; size?: number } => !!f)
        .map((f) => asEntry(f.path, f.size)),
      groups: null,
    };
  }

  if (
    scopeNorm === "verifier" ||
    scopeNorm === "eval" ||
    scopeNorm === "evaluation"
  ) {
    const entries: TreeEntry[] = [];
    for (const f of relFiles) {
      if (
        f.path === "result.json" ||
        f.path.startsWith("evaluation/") ||
        f.path.startsWith("eval_staging/")
      ) {
        entries.push(asEntry(f.path, f.size));
      }
    }
    return { entries, groups: null };
  }

  if (scopeNorm === "artifacts") {
    const entries: TreeEntry[] = [];
    for (const f of relFiles) {
      if (
        f.path.startsWith("artifacts/") ||
        f.path.startsWith("harness/") ||
        f.path.startsWith("agent/artifacts/")
      ) {
        entries.push(asEntry(f.path, f.size));
      }
    }
    return { entries, groups: null };
  }

  if (scopeNorm === "agent") {
    const entries: TreeEntry[] = [];
    const profileKeys = new Set<string>();
    for (const f of relFiles) {
      if (!f.path.startsWith("agent/")) continue;
      let profile_id: string | null = null;
      let invocation: string | null = null;
      const m = f.path.match(/^agent\/invocations\/([^/]+)\//);
      if (m) {
        invocation = m[1];
        profile_id = invProfileByDir?.get(m[1]) ?? null;
        if (profile_id) profileKeys.add(profile_id);
      }
      entries.push(asEntry(f.path, f.size, { profile_id, invocation }));
    }
    const groups =
      profileKeys.size >= 2
        ? [...profileKeys].map((k) => ({
            key: k,
            profile_id: k,
            label: k,
          }))
        : null;
    return { entries, groups };
  }

  return {
    entries: relFiles.map((f) => asEntry(f.path, f.size)),
    groups: null,
  };
}
