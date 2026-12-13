/** Thin Trial meta reader for uploaded Attempts (canonical `summary.projection` + legacy fallback). */

import type { TrialProjection } from "@ageval/shared/lib/evidence.gen";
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
  isCanonicalProjection,
  legacyFormatLatencyMs,
  legacySummarizeUsage,
} from "./usage";

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function observationalBag(value: unknown): Record<string, unknown> | null {
  const bag = asRecord(value);
  return bag && Object.keys(bag).length ? bag : null;
}

function nonemptyStr(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function replayFromDocs(
  result: Record<string, unknown>,
  summary: Record<string, unknown>,
): Trial["replay"] {
  const doc = asRecord(result.replay) ?? asRecord(summary.replay);
  const parent = nonemptyStr(doc?.parent_attempt_id);
  if (!doc || !parent) return null;
  const point = asRecord(doc.first_divergence);
  const ordinal = doc.ordinal ?? point?.ordinal;
  return {
    parent_attempt_id: parent,
    format: doc.format === "ageval.replay/1" ? "ageval.replay/1" : undefined,
    source_locked_config_digest:
      typeof doc.source_locked_config_digest === "string"
        ? doc.source_locked_config_digest
        : undefined,
    child_locked_config_digest:
      typeof doc.child_locked_config_digest === "string"
        ? doc.child_locked_config_digest
        : undefined,
    tool_semantics:
      typeof doc.tool_semantics === "string" ? doc.tool_semantics : undefined,
    tool_semantics_version:
      typeof doc.tool_semantics_version === "string"
        ? doc.tool_semantics_version
        : undefined,
    status: typeof doc.status === "string" ? doc.status : null,
    comparator: typeof doc.comparator === "string" ? doc.comparator : undefined,
    comparator_options: asRecord(doc.comparator_options) ?? undefined,
    actions_executed:
      typeof doc.actions_executed === "number" ? doc.actions_executed : undefined,
    actions_planned:
      typeof doc.actions_planned === "number" ? doc.actions_planned : undefined,
    evaluated: typeof doc.evaluated === "boolean" ? doc.evaluated : undefined,
    reproduced_failure:
      typeof doc.reproduced_failure === "boolean"
        ? doc.reproduced_failure
        : undefined,
    source_mcp_servers: asRecord(doc.source_mcp_servers) ?? undefined,
    target_mcp_servers: asRecord(doc.target_mcp_servers) ?? undefined,
    applied_overrides: asRecord(doc.applied_overrides) ?? undefined,
    state_diff_summary:
      typeof doc.state_diff_summary === "string"
        ? doc.state_diff_summary
        : undefined,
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
          tool_call_id:
            typeof point.tool_call_id === "string"
              ? point.tool_call_id
              : undefined,
          artifact_id:
            typeof point.artifact_id === "string" ? point.artifact_id : undefined,
          server: typeof point.server === "string" ? point.server : undefined,
          tool_name:
            typeof point.tool_name === "string" ? point.tool_name : undefined,
          path: typeof point.path === "string" ? point.path : undefined,
          diff_summary:
            typeof point.diff_summary === "string"
              ? point.diff_summary
              : undefined,
        }
      : null,
  };
}

function forkFromDocs(
  result: Record<string, unknown>,
  summary: Record<string, unknown>,
): Trial["fork"] {
  const doc = asRecord(result.fork) ?? asRecord(summary.fork);
  const parent = nonemptyStr(doc?.parent_attempt_id);
  if (!doc || !parent) return null;
  return {
    parent_attempt_id: parent,
    checkpoint_seq:
      typeof doc.checkpoint_seq === "number" ? doc.checkpoint_seq : null,
    source_model: typeof doc.source_model === "string" ? doc.source_model : "",
    continuation_model:
      typeof doc.continuation_model === "string" ? doc.continuation_model : "",
  };
}

/** Legacy fallback for pre-existing archives sealed before `summary.projection`. */
function legacyActorsAndTokens(opts: {
  lock: Record<string, unknown>;
  result: Record<string, unknown>;
  invMetas: Array<{ dirname: string; meta: Record<string, unknown> }>;
  trajectorySteps?: TrajectoryStep[];
}): {
  actors: TrialActor[];
  framework: string | null;
  environment: string | null;
  token_timing: Trial["token_timing"];
} {
  const { lock, result, invMetas, trajectorySteps } = opts;
  const byId = new Map<string, Record<string, unknown>>();
  if (Array.isArray(lock.profiles)) {
    for (const item of lock.profiles) {
      const rec = asRecord(item);
      const pid = nonemptyStr(rec?.id);
      if (rec && pid) byId.set(pid, rec);
    }
  }
  const overlayBindings =
    asRecord(asRecord(lock.job_overlay)?.agent_profiles) ?? {};

  const orderedIds: string[] = [];
  const invModel = new Map<string, string>();
  const invExecutor = new Map<string, string>();
  const invEntry = new Map<string, string>();
  const invEffort = new Map<string, string>();
  const latencySum = new Map<string, number>();
  const invokeCount = new Map<string, number>();

  for (const { meta } of invMetas) {
    const pid = nonemptyStr(meta.profile_id);
    if (!pid) continue;
    if (!orderedIds.includes(pid)) orderedIds.push(pid);
    const mid = nonemptyStr(meta.model) ?? nonemptyStr(meta.locked_model);
    if (mid) invModel.set(pid, mid);
    const ek = nonemptyStr(meta.executor_kind);
    if (ek) invExecutor.set(pid, ek);
    const acpEntry = nonemptyStr(meta.acp_entry_id);
    if (acpEntry) invEntry.set(pid, acpEntry);
    const eff =
      nonemptyStr(meta.actual_reasoning_effort) ??
      nonemptyStr(meta.locked_reasoning_effort);
    if (eff) invEffort.set(pid, eff);
    invokeCount.set(pid, (invokeCount.get(pid) || 0) + 1);
    const lat = asFiniteNumber(meta.latency_ms);
    if (lat != null) latencySum.set(pid, (latencySum.get(pid) || 0) + lat);
  }

  const jsonlUsage = new Map<string, Record<string, unknown>>();
  const jsonlExtra = new Map<string, Record<string, unknown>>();
  const jsonlLatency = new Map<string, number>();
  const jsonlCount = new Map<string, number>();
  for (const step of trajectorySteps || []) {
    if (step.type !== "terminal") continue;
    const pid =
      nonemptyStr(step.profile_id) ?? nonemptyStr(step.metadata?.profile_id);
    if (!pid) continue;
    if (!orderedIds.includes(pid)) orderedIds.push(pid);
    if (step.usage && typeof step.usage === "object") {
      jsonlUsage.set(pid, step.usage);
    }
    if (step.extra && typeof step.extra === "object") {
      jsonlExtra.set(pid, step.extra);
    }
    const elapsed =
      asFiniteNumber(step.elapsed_ms) ??
      asFiniteNumber(step.metadata?.latency_ms);
    if (elapsed != null && elapsed >= 0) {
      jsonlLatency.set(pid, (jsonlLatency.get(pid) || 0) + elapsed);
      jsonlCount.set(pid, (jsonlCount.get(pid) || 0) + 1);
    }
    const mid =
      nonemptyStr(step.model) ??
      nonemptyStr(step.metadata?.model) ??
      nonemptyStr(step.metadata?.locked_model);
    if (mid) invModel.set(pid, mid);
    const ek = nonemptyStr(step.metadata?.executor_kind);
    if (ek) invExecutor.set(pid, ek);
  }
  if (orderedIds.length === 0) {
    for (const pid of byId.keys()) orderedIds.push(pid);
  }

  const actors: TrialActor[] = [];
  const executors: string[] = [];
  for (const pid of orderedIds) {
    const p = byId.get(pid) || { id: pid };
    const overlay = asRecord(overlayBindings[pid]);
    const ex =
      nonemptyStr(p.executor) ??
      invExecutor.get(pid) ??
      nonemptyStr(overlay?.executor);
    if (ex && !executors.includes(ex)) executors.push(ex);
    const model =
      invModel.get(pid) ?? nonemptyStr(p.model) ?? nonemptyStr(overlay?.model);
    const effort =
      invEffort.get(pid) ??
      reasoningEffortFromBinding(overlay) ??
      reasoningEffortFromBinding(p) ??
      null;
    const binding = overlay ?? p;
    const entry =
      nonemptyStr(binding.entry) ??
      nonemptyStr(asRecord(binding.options)?.entry) ??
      nonemptyStr(p.entry) ??
      nonemptyStr(asRecord(p.options)?.entry);
    const rawName = displayAgentName(
      entry && binding.entry !== entry ? { ...binding, entry } : binding,
    );
    const agent =
      (rawName && rawName !== "acp" ? rawName : null) ??
      invEntry.get(pid) ??
      pid;
    const nInv = jsonlCount.get(pid) || invokeCount.get(pid) || 0;
    const latTotal = jsonlLatency.has(pid)
      ? jsonlLatency.get(pid)
      : latencySum.get(pid);
    const usageSummary = legacySummarizeUsage(
      jsonlUsage.get(pid) ?? null,
      jsonlExtra.get(pid) ?? null,
    );
    actors.push({
      role: pid,
      agent,
      model,
      reasoning_effort: effort,
      profile_id: pid,
      executor_kind: ex,
      invokes: nInv,
      latency_ms_sum: latTotal ?? null,
      time_label: legacyFormatLatencyMs(latTotal, nInv),
      usage: usageSummary,
      usage_label: usageSummary?.label ?? null,
    });
  }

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
    const inp =
      typeof u.display_input_tokens === "number"
        ? u.display_input_tokens
        : u.input_tokens;
    if (typeof inp === "number") {
      anyTok = true;
      const cr =
        typeof u.cached_read_tokens === "number" ? u.cached_read_tokens : 0;
      cached += cr;
      uncached += Math.max(0, inp - cr);
    }
  }
  const token_timing: Trial["token_timing"] = anyTok
    ? {
        schema: "ageval.token_timing/1",
        segments: [
          {
            id: "cached_input",
            label: "Cached Input",
            tokens: Math.round(cached),
          },
          {
            id: "uncached_input",
            label: "Uncached Input",
            tokens: Math.round(uncached),
          },
          { id: "output", label: "Output", tokens: Math.round(output) },
        ],
        total_tokens: Math.round(cached + uncached + output),
      }
    : null;

  const environment =
    nonemptyStr(lock.environment) ??
    nonemptyStr(result.kind) ??
    environmentFromOverlay(lock.job_overlay as JobOverlay | undefined);

  return {
    actors,
    framework: executors[0] ?? null,
    environment,
    token_timing,
  };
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
  const {
    runId,
    taskId,
    relFiles,
    result,
    summary,
    lock,
    invMetas,
    trajectorySteps,
  } = opts;
  const tabs = availableTabsFromPaths(relFiles);
  const nestedResult = asRecord(summary.result) ?? {};

  const rawStatus =
    nonemptyStr(result.status) ??
    nonemptyStr(nestedResult.status) ??
    nonemptyStr(summary.status);
  const status = rawStatus ? rawStatus.toUpperCase() : null;

  let score: number | null = null;
  for (const v of [result.score, nestedResult.score, summary.score]) {
    if (typeof v === "number" && !Number.isNaN(v)) {
      score = v;
      break;
    }
  }

  const errRaw = result.error ?? nestedResult.error ?? summary.error;
  const error = (
    typeof errRaw === "string" || asRecord(errRaw) ? errRaw : null
  ) as Trial["error"];
  const limit =
    nonemptyStr(result.limit) ??
    nonemptyStr(nestedResult.limit) ??
    nonemptyStr(summary.limit);

  const phase_timing = (asRecord(summary.phase_timing) ??
    null) as Trial["phase_timing"];
  const phaseStarted = nonemptyStr(phase_timing?.started_at);
  const prov = asRecord(lock.provenance);
  const upstream = asRecord(prov?.upstream);
  const lockDatasetId = nonemptyStr(lock.dataset_id);
  const lockDatasetVersion = nonemptyStr(lock.dataset_version);

  const invCount =
    (typeof result.agent_invocations === "number" &&
      result.agent_invocations) ||
    (typeof nestedResult.agent_invocations === "number" &&
      nestedResult.agent_invocations) ||
    (typeof summary.agent_invocations === "number" &&
      summary.agent_invocations) ||
    invMetas.length ||
    null;

  const canonical: TrialProjection | null = isCanonicalProjection(
    summary.projection,
  )
    ? summary.projection
    : null;

  const base: Omit<
    Trial,
    | "actors"
    | "agent_label"
    | "model_label"
    | "framework"
    | "executor_kind"
    | "environment"
    | "started"
    | "duration"
    | "usage"
    | "token_timing"
    | "check_counts"
    | "trajectory_counts"
    | "upstream_url"
    | "upstream_name"
    | "upstream_ref"
    | "dataset_id"
    | "dataset_version"
    | "dataset_ref"
  > = {
    trial_id: runId,
    run_id: runId,
    task_id: taskId,
    status,
    score,
    reward: score,
    error,
    limit,
    phase_timing,
    has_evidence: true,
    available_tabs: tabs,
    agent_invocations: invCount,
    harness_kind:
      nonemptyStr(result.harness_kind) ?? nonemptyStr(summary.harness_kind),
    fork: forkFromDocs(result, summary),
    replay: replayFromDocs(result, summary),
    provenance: prov,
    note: null,
    extra: observationalBag(summary.extra),
  };

  if (canonical) {
    return {
      ...base,
      actors: canonical.actors,
      agent_label: canonical.agent_label,
      model_label: canonical.model_label,
      framework: canonical.framework,
      executor_kind: canonical.executor_kind,
      environment: canonical.environment,
      started: canonical.started ?? phaseStarted,
      duration: canonical.duration ?? durationFromPhaseTiming(phase_timing),
      usage: canonical.usage,
      token_timing: canonical.token_timing,
      check_counts: canonical.check_counts,
      trajectory_counts: canonical.trajectory_counts,
      upstream_url: canonical.upstream_url ?? nonemptyStr(upstream?.url),
      upstream_name: canonical.upstream_name ?? nonemptyStr(upstream?.name),
      upstream_ref: canonical.upstream_ref ?? nonemptyStr(upstream?.ref),
      dataset_id: canonical.dataset_id ?? lockDatasetId,
      dataset_version: canonical.dataset_version ?? lockDatasetVersion,
      dataset_ref:
        canonical.dataset_ref ?? datasetRef(lockDatasetId, lockDatasetVersion),
    };
  }

  const legacy = legacyActorsAndTokens({
    lock,
    result: Object.keys(result).length ? result : nestedResult,
    invMetas,
    trajectorySteps,
  });

  return {
    ...base,
    actors: legacy.actors,
    agent_label: legacy.actors.length === 1 ? legacy.actors[0].role : null,
    model_label:
      legacy.actors.length === 1 ? (legacy.actors[0].model ?? null) : null,
    framework: legacy.framework,
    executor_kind: legacy.framework,
    environment: legacy.environment,
    started: phaseStarted,
    duration: durationFromPhaseTiming(phase_timing),
    usage: null,
    token_timing: legacy.token_timing,
    check_counts: null,
    trajectory_counts: null,
    upstream_url: nonemptyStr(upstream?.url),
    upstream_name: nonemptyStr(upstream?.name),
    upstream_ref: nonemptyStr(upstream?.ref),
    dataset_id: lockDatasetId,
    dataset_version: lockDatasetVersion,
    dataset_ref: datasetRef(lockDatasetId, lockDatasetVersion),
  };
}
