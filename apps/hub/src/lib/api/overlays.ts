/** Lock/suite job overlay types and pure formatting/extraction helpers. */

/** Nested profile `model:`. */
export type HubModelSpec = {
  id: string;
  api?: string;
  reasoning?: { effort?: string };
  timeout?: number;
  watchdog?: number;
  extra?: Record<string, unknown>;
};

export type JobOverlayProfile = {
  executor?: string;
  /** Nested object only. A stored string id is coerced when a profile is emitted. */
  model?: HubModelSpec;
  base_url?: string;
  api_key?: string;
  label?: string;
  agent_ref?: string;
  options?: { entry?: string };
  overlays?: string[];
  extensions?: Array<{ plugin?: string; options?: Record<string, unknown> }>;
};

/** Current lock/suite overlay: box kind + agent_profiles. */
export type JobOverlay = {
  environment?: string;
  environment_options?: Record<string, unknown>;
  agent_profiles?: Record<string, JobOverlayProfile>;
};

/** Profiles preview lines. A stored string id is written as nested `model.id`. */
export function formatJobOverlayModel(
  model: HubModelSpec | string | null | undefined,
): string[] {
  const spec: HubModelSpec | undefined =
    typeof model === "string"
      ? model.trim()
        ? { id: model.trim() }
        : undefined
      : (model ?? undefined);
  if (!spec) return [];
  const id = spec.id.trim();
  if (!id) return [];
  const lines = ["    model:", `      id: ${id}`];
  const api = spec.api?.trim() ?? "";
  if (api) lines.push(`      api: ${api}`);
  const effort = spec.reasoning?.effort?.trim() ?? "";
  if (effort) {
    lines.push("      reasoning:");
    lines.push(`        effort: ${effort}`);
  }
  if (typeof spec.timeout === "number") lines.push(`      timeout: ${spec.timeout}`);
  if (typeof spec.watchdog === "number") lines.push(`      watchdog: ${spec.watchdog}`);
  if (spec.extra && Object.keys(spec.extra).length > 0) {
    lines.push(`      extra: ${JSON.stringify(spec.extra)}`);
  }
  return lines;
}

export function overlayAgentProfiles(
  overlay: JobOverlay | null | undefined,
): Record<string, JobOverlayProfile> {
  const profiles = overlay?.agent_profiles;
  if (!profiles || typeof profiles !== "object") return {};
  return profiles;
}

export function environmentFromOverlay(
  overlay: JobOverlay | null | undefined,
): string | null {
  const env = overlay?.environment;
  if (typeof env === "string" && env.trim()) return env.trim();
  return null;
}

/** Published Hub id + version from an agent_ref. Null for file:/local/ refs. */
export function parsePublishedAgentRef(
  ref: string | undefined | null,
): { packageId: string; version: string; digest12: string } | null {
  if (!ref || ref.startsWith("file:")) return null;
  const at = ref.indexOf("@");
  if (at <= 0) return null;
  const packageId = ref.slice(0, at);
  if (!packageId.includes("/") || packageId.startsWith("local/")) return null;
  const rest = ref.slice(at + 1);
  const plus = rest.indexOf("+");
  const version = (plus >= 0 ? rest.slice(0, plus) : rest).trim();
  if (!version) return null;
  const digestPart = plus >= 0 ? rest.slice(plus + 1).trim() : "";
  const digest12 = digestPart.startsWith("sha256:")
    ? digestPart.slice("sha256:".length)
    : digestPart;
  return { packageId, version, digest12 };
}

function overlayPathList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const path = String(item || "").trim();
    if (!path.startsWith("overlays/") || seen.has(path)) continue;
    seen.add(path);
    out.push(path);
  }
  return out;
}

/** Split job_overlay overlay paths: Dataset (no published agent_ref) vs Agent packages. */
export function splitJobOverlaySources(
  overlay: JobOverlay | null | undefined,
): {
  jobPrefixes: string[];
  agents: { ref: string; packageId: string; prefixes: string[] }[];
} {
  const jobPrefixes: string[] = [];
  const jobSeen = new Set<string>();
  const byPackage = new Map<string, { ref: string; prefixes: string[]; seen: Set<string> }>();
  const profiles = overlayAgentProfiles(overlay);
  if (!Object.keys(profiles).length) return { jobPrefixes, agents: [] };
  for (const raw of Object.values(profiles)) {
    if (!raw) continue;
    const paths = overlayPathList(raw.overlays);
    if (!paths.length) continue;
    const parsed = parsePublishedAgentRef(raw.agent_ref);
    if (parsed) {
      let group = byPackage.get(parsed.packageId);
      if (!group) {
        group = { ref: String(raw.agent_ref).trim(), prefixes: [], seen: new Set() };
        byPackage.set(parsed.packageId, group);
      }
      for (const path of paths) {
        if (group.seen.has(path)) continue;
        group.seen.add(path);
        group.prefixes.push(path);
      }
      continue;
    }
    for (const path of paths) {
      if (jobSeen.has(path)) continue;
      jobSeen.add(path);
      jobPrefixes.push(path);
    }
  }
  return {
    jobPrefixes,
    agents: [...byPackage.entries()].map(([packageId, group]) => ({
      ref: group.ref,
      packageId,
      prefixes: group.prefixes,
    })),
  };
}
