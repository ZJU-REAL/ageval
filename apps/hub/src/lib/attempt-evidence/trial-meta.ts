/** Project uploaded Attempt JSON documents and trajectory steps into viewer Trial shape. */

import type {
  Trial,
  TrialActor,
  TrajectoryStep,
} from "@ageval/shared/lib/trial-types";
import {
  datasetRef,
  displayAgentName,
  reasoningEffortFromBinding,
} from "@ageval/shared/lib/utils";
import { environmentFromOverlay, type JobOverlay } from "@/lib/api";

import { availableTabsFromPaths } from "./paths";
import {
  asFiniteNumber,
  durationFromPhaseTiming,
  formatLatencyMs,
  summarizeUsage,
} from "./usage";

function observationalBag(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const bag = value as Record<string, unknown>;
  return Object.keys(bag).length ? bag : null;
}

function projectedAcpEntry(profile: unknown): string {
  if (!profile || typeof profile !== "object" || Array.isArray(profile)) return "";
  const rec = profile as Record<string, unknown>;
  if (typeof rec.entry === "string" && rec.entry.trim()) return rec.entry.trim();
  const opts = rec.options;
  if (opts && typeof opts === "object" && !Array.isArray(opts)) {
    const val = (opts as Record<string, unknown>).entry;
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "";
}

function displayBinding(
  profile: Record<string, unknown>,
  overlay: unknown,
): Record<string, unknown> {
  const src =
    overlay && typeof overlay === "object" && !Array.isArray(overlay)
      ? (overlay as Record<string, unknown>)
      : profile;
  const entry = projectedAcpEntry(src) || projectedAcpEntry(profile);
  if (!entry || src.entry === entry) return src;
  return { ...src, entry };
}

/** Same axis as Jobs: label -> ACP entry -> executor. Never show transport `acp`. */
function actorAgentName(
  profile: Record<string, unknown>,
  overlay: unknown,
  invEntry: string | undefined,
): string {
  const name = displayAgentName(displayBinding(profile, overlay));
  if (name && name !== "acp") return name;
  if (invEntry && invEntry.trim()) return invEntry.trim();
  const pid = profile.id;
  if (typeof pid === "string" && pid.trim()) return pid.trim();
  return "";
}

function environmentKind(
  lock: Record<string, unknown>,
  result: Record<string, unknown>,
): string | null {
  for (const raw of [lock.environment, result.kind]) {
    if (typeof raw === "string" && raw.trim()) return raw.trim();
  }
  return environmentFromOverlay(lock.job_overlay as JobOverlay | undefined);
}

function terminalProfileId(step: TrajectoryStep): string | null {
  if (typeof step.profile_id === "string" && step.profile_id) return step.profile_id;
  const meta = step.metadata;
  if (meta && typeof meta.profile_id === "string" && meta.profile_id) {
    return meta.profile_id;
  }
  return null;
}

function terminalElapsedMs(step: TrajectoryStep): number | null {
  const direct = asFiniteNumber(step.elapsed_ms);
  if (direct != null && direct >= 0) return direct;
  const lat = asFiniteNumber(step.metadata?.latency_ms);
  if (lat != null && lat >= 0) return lat;
  return null;
}

function replayFromDocs(
  result: Record<string, unknown>,
  summary: Record<string, unknown>,
): Trial["replay"] {
  const raw =
    (result.replay && typeof result.replay === "object" ? result.replay : null) ||
    (summary.replay && typeof summary.replay === "object" ? summary.replay : null);
  if (!raw || Array.isArray(raw)) return null;
  const doc = raw as Record<string, unknown>;
  const parent = doc.parent_attempt_id;
  if (typeof parent !== "string" || !parent.trim()) return null;
  const point =
    doc.first_divergence && typeof doc.first_divergence === "object"
      ? (doc.first_divergence as Record<string, unknown>)
      : null;
  const ordinal = doc.ordinal ?? point?.ordinal;
  return {
    parent_attempt_id: parent,
    status: typeof doc.status === "string" ? doc.status : null,
    field:
      typeof doc.field === "string"
        ? doc.field
        : typeof point?.field === "string"
          ? point.field
          : null,
    ordinal: typeof ordinal === "number" ? ordinal : null,
    artifact_id:
      typeof doc.artifact_id === "string"
        ? doc.artifact_id
        : typeof point?.artifact_id === "string"
          ? point.artifact_id
          : null,
    first_divergence: point
      ? {
          field: typeof point.field === "string" ? point.field : null,
          ordinal: typeof point.ordinal === "number" ? point.ordinal : null,
          artifact_id:
            typeof point.artifact_id === "string" ? point.artifact_id : null,
        }
      : null,
  };
}

function forkFromDocs(
  result: Record<string, unknown>,
  summary: Record<string, unknown>,
): Trial["fork"] {
  const raw =
    (result.fork && typeof result.fork === "object" ? result.fork : null) ||
    (summary.fork && typeof summary.fork === "object" ? summary.fork : null);
  if (!raw || Array.isArray(raw)) return null;
  const doc = raw as Record<string, unknown>;
  const parent = doc.parent_attempt_id;
  if (typeof parent !== "string" || !parent.trim()) return null;
  const seq = doc.checkpoint_seq;
  return {
    parent_attempt_id: parent,
    checkpoint_seq: typeof seq === "number" ? seq : null,
    source_model: typeof doc.source_model === "string" ? doc.source_model : "",
    continuation_model:
      typeof doc.continuation_model === "string" ? doc.continuation_model : "",
  };
}

function buildTokenTiming(actors: TrialActor[]): Trial["token_timing"] {
  let cached = 0;
  let uncached = 0;
  let output = 0;
  let anyTok = false;
  for (const a of actors) {
    const u = a.usage;
    if (!u) continue;
    if (typeof u.output_tokens === "number") {
      output += u.output_tokens;
      anyTok = true;
    }
    if (typeof u.input_tokens === "number") {
      anyTok = true;
      const cr =
        typeof u.cached_read_tokens === "number" ? u.cached_read_tokens : 0;
      cached += cr;
      uncached += Math.max(0, u.input_tokens - cr);
    }
  }
  if (!anyTok) return null;
  return {
    schema: "ageval.token_timing/1",
    segments: [
      { id: "cached_input", label: "Cached Input", tokens: Math.round(cached) },
      {
        id: "uncached_input",
        label: "Uncached Input",
        tokens: Math.round(uncached),
      },
      { id: "output", label: "Output", tokens: Math.round(output) },
    ],
    total_tokens: Math.round(cached + uncached + output),
  };
}

function buildActorsAndExecutors(opts: {
  lock: Record<string, unknown>;
  invMetas: Array<{ dirname: string; meta: Record<string, unknown> }>;
  trajectorySteps?: TrajectoryStep[];
}): { actors: TrialActor[]; executors: string[] } {
  const { lock, invMetas, trajectorySteps } = opts;
  const profilesRaw = Array.isArray(lock.profiles) ? lock.profiles : [];
  const byId = new Map<string, Record<string, unknown>>();
  for (const p of profilesRaw) {
    if (p && typeof p === "object" && !Array.isArray(p)) {
      const pid = (p as Record<string, unknown>).id;
      if (typeof pid === "string" && pid) {
        byId.set(pid, p as Record<string, unknown>);
      }
    }
  }

  const orderedIds: string[] = [];
  const invModel = new Map<string, string>();
  const invExecutor = new Map<string, string>();
  const invEntry = new Map<string, string>();
  const invEffort = new Map<string, string>();
  const overlayBindings =
    lock.job_overlay &&
    typeof lock.job_overlay === "object" &&
    (lock.job_overlay as Record<string, unknown>).agent_profiles &&
    typeof (lock.job_overlay as Record<string, unknown>).agent_profiles ===
      "object"
      ? ((lock.job_overlay as Record<string, unknown>).agent_profiles as Record<
          string,
          unknown
        >)
      : {};
  const latencySum = new Map<string, number>();
  const invokeCount = new Map<string, number>();

  for (const { meta } of invMetas) {
    const pid = meta.profile_id;
    if (typeof pid !== "string" || !pid) continue;
    if (!orderedIds.includes(pid)) orderedIds.push(pid);
    const mid = meta.model ?? meta.locked_model;
    if (typeof mid === "string" && mid) invModel.set(pid, mid);
    const ek = meta.executor_kind;
    if (typeof ek === "string" && ek) invExecutor.set(pid, ek);
    const acpEntry = meta.acp_entry_id;
    if (typeof acpEntry === "string" && acpEntry.trim()) {
      invEntry.set(pid, acpEntry.trim());
    }
    const effort =
      (typeof meta.actual_reasoning_effort === "string" &&
        meta.actual_reasoning_effort.trim()) ||
      (typeof meta.locked_reasoning_effort === "string" &&
        meta.locked_reasoning_effort.trim()) ||
      "";
    if (effort) invEffort.set(pid, effort);
    invokeCount.set(pid, (invokeCount.get(pid) || 0) + 1);
    const lat = meta.latency_ms;
    if (typeof lat === "number" && !Number.isNaN(lat)) {
      latencySum.set(pid, (latencySum.get(pid) || 0) + lat);
    }
  }

  const jsonlUsage = new Map<string, Record<string, unknown>>();
  const jsonlExtra = new Map<string, Record<string, unknown>>();
  const jsonlLatency = new Map<string, number>();
  const jsonlCount = new Map<string, number>();
  for (const step of trajectorySteps || []) {
    if (step.type !== "terminal") continue;
    const pid = terminalProfileId(step);
    if (!pid) continue;
    if (!orderedIds.includes(pid)) orderedIds.push(pid);
    if (step.usage && typeof step.usage === "object") {
      jsonlUsage.set(pid, step.usage);
    }
    if (step.extra && typeof step.extra === "object") {
      jsonlExtra.set(pid, step.extra);
    }
    const elapsed = terminalElapsedMs(step);
    if (elapsed != null) {
      jsonlLatency.set(pid, (jsonlLatency.get(pid) || 0) + elapsed);
      jsonlCount.set(pid, (jsonlCount.get(pid) || 0) + 1);
    }
    const mid = step.model ?? step.metadata?.model ?? step.metadata?.locked_model;
    if (typeof mid === "string" && mid) invModel.set(pid, mid);
    const ek = step.metadata?.executor_kind;
    if (typeof ek === "string" && ek) invExecutor.set(pid, ek);
  }
  if (orderedIds.length === 0) {
    for (const pid of byId.keys()) orderedIds.push(pid);
  }

  const actors: TrialActor[] = [];
  const executors: string[] = [];
  for (const pid of orderedIds) {
    const p = byId.get(pid) || { id: pid };
    let ex = typeof p.executor === "string" ? p.executor : null;
    if (!ex) ex = invExecutor.get(pid) || null;
    if (ex && !executors.includes(ex)) executors.push(ex);
    const model =
      invModel.get(pid) || (typeof p.model === "string" ? p.model : null);
    const overlay = overlayBindings[pid];
    const effort =
      invEffort.get(pid) ||
      reasoningEffortFromBinding(overlay) ||
      reasoningEffortFromBinding(p) ||
      null;
    const agentCol = actorAgentName(p, overlay, invEntry.get(pid)) || pid;
    const nInv = jsonlCount.get(pid) || invokeCount.get(pid) || 0;
    const latTotal = jsonlLatency.has(pid)
      ? jsonlLatency.get(pid)
      : latencySum.get(pid);
    const usageSummary = summarizeUsage(
      jsonlUsage.get(pid) ?? null,
      jsonlExtra.get(pid) ?? null,
    );
    actors.push({
      role: pid,
      agent: agentCol,
      model,
      reasoning_effort: effort,
      profile_id: pid,
      invokes: nInv,
      latency_ms_sum: latTotal ?? null,
      time_label: formatLatencyMs(latTotal, nInv),
      usage: usageSummary,
      usage_label: usageSummary?.label ?? null,
    });
  }
  return { actors, executors };
}

export function buildTrialMeta(opts: {
  runId: string;
  taskId: string;
  relFiles: string[];
  result: Record<string, unknown>;
  summary: Record<string, unknown>;
  lock: Record<string, unknown>;
  invMetas: Array<{ dirname: string; meta: Record<string, unknown> }>;
  trajectorySteps?: TrajectoryStep[];
}): Trial {
  const { runId, taskId, relFiles, result, summary, lock, invMetas, trajectorySteps } =
    opts;
  const tabs = availableTabsFromPaths(relFiles);

  let status =
    (typeof result.status === "string" && result.status) ||
    (typeof summary.status === "string" && summary.status) ||
    null;
  if (status) status = status.toUpperCase();

  let score: number | null = null;
  for (const v of [result.score, summary.score]) {
    if (typeof v === "number" && !Number.isNaN(v)) {
      score = v;
      break;
    }
  }

  const errRaw = result.error ?? summary.error;
  const error = (
    typeof errRaw === "string" ||
    (errRaw && typeof errRaw === "object" && !Array.isArray(errRaw))
      ? errRaw
      : null
  ) as Trial["error"];
  const limitRaw = result.limit ?? summary.limit;
  const limit =
    typeof limitRaw === "string" && limitRaw.trim() ? limitRaw : null;

  const { actors, executors } = buildActorsAndExecutors({
    lock,
    invMetas,
    trajectorySteps,
  });

  const prov =
    lock.provenance && typeof lock.provenance === "object"
      ? (lock.provenance as Record<string, unknown>)
      : null;
  const upstream =
    prov?.upstream && typeof prov.upstream === "object"
      ? (prov.upstream as Record<string, unknown>)
      : null;

  const phase_timing = (
    summary.phase_timing && typeof summary.phase_timing === "object"
      ? summary.phase_timing
      : null
  ) as Trial["phase_timing"];
  const started =
    phase_timing && typeof phase_timing.started_at === "string"
      ? phase_timing.started_at
      : null;
  const duration = durationFromPhaseTiming(phase_timing);

  const invCount =
    (typeof result.agent_invocations === "number" && result.agent_invocations) ||
    (typeof summary.agent_invocations === "number" && summary.agent_invocations) ||
    invMetas.length ||
    null;

  return {
    trial_id: runId,
    run_id: runId,
    task_id: taskId,
    status,
    score,
    reward: score,
    error,
    limit,
    started,
    duration,
    phase_timing,
    token_timing: buildTokenTiming(actors),
    has_evidence: true,
    available_tabs: tabs,
    agent_invocations: invCount,
    harness_kind:
      (typeof result.harness_kind === "string" && result.harness_kind) ||
      (typeof summary.harness_kind === "string" && summary.harness_kind) ||
      null,
    framework: executors[0] || null,
    environment: environmentKind(lock, result),
    actors,
    agent_label: actors.length === 1 ? actors[0].role : null,
    model_label: actors.length === 1 ? actors[0].model ?? null : null,
    fork: forkFromDocs(result, summary),
    replay: replayFromDocs(result, summary),
    executor_kind: executors[0] || null,
    provenance: prov,
    upstream_url:
      typeof upstream?.url === "string" && upstream.url.trim()
        ? upstream.url
        : null,
    upstream_name:
      typeof upstream?.name === "string" && upstream.name.trim()
        ? upstream.name
        : null,
    upstream_ref:
      typeof upstream?.ref === "string" && upstream.ref.trim()
        ? upstream.ref
        : null,
    note: null,
    extra: observationalBag(summary.extra),
    dataset_id: typeof lock.dataset_id === "string" ? lock.dataset_id : null,
    dataset_version:
      typeof lock.dataset_version === "string" ? lock.dataset_version : null,
    dataset_ref: datasetRef(
      typeof lock.dataset_id === "string" ? lock.dataset_id : null,
      typeof lock.dataset_version === "string" ? lock.dataset_version : null,
    ),
  };
}
