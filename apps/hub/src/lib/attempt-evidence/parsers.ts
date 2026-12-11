/** Parsers for Attempt checks.json and trajectory.jsonl archives. */

import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";

const MAX_TRAJECTORY_STEPS = 2_000;
const MAX_JSONL_LINE = 64_000;
const MAX_STEP_CONTENT = 8_000;

export type AttemptCheck = {
  id: string;
  title?: string | null;
  status?: string | null;
  score?: number | null;
  script?: string | null;
  environment?: string | null;
  exit_code?: number | null;
  stdout?: string | null;
  stderr?: string | null;
};

function asObject(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** Sibling extra, else already-sealed usage.extra on old jsonl. Empty omitted. */
export function terminalExtra(
  rec: Record<string, unknown>,
): Record<string, unknown> | null {
  const sibling = asObject(rec.extra);
  if (sibling && Object.keys(sibling).length) return sibling;
  const usage = asObject(rec.usage);
  const nested = usage ? asObject(usage.extra) : null;
  if (nested && Object.keys(nested).length) return nested;
  return null;
}

export function parseChecksJson(text: string): AttemptCheck[] {
  try {
    const data = JSON.parse(text) as unknown;
    if (!data || typeof data !== "object" || Array.isArray(data)) return [];
    const raw = (data as { checks?: unknown }).checks;
    if (!Array.isArray(raw)) return [];
    const out: AttemptCheck[] = [];
    for (const item of raw) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      const rec = item as Record<string, unknown>;
      if (typeof rec.id !== "string" || !rec.id.trim()) continue;
      out.push({
        id: rec.id,
        title: typeof rec.title === "string" ? rec.title : null,
        status: typeof rec.status === "string" ? rec.status : null,
        score:
          typeof rec.score === "number" && Number.isFinite(rec.score)
            ? rec.score
            : null,
        script: typeof rec.script === "string" ? rec.script : null,
        environment:
          typeof rec.environment === "string" ? rec.environment : null,
        exit_code:
          typeof rec.exit_code === "number" && Number.isInteger(rec.exit_code)
            ? rec.exit_code
            : null,
        stdout: typeof rec.stdout === "string" ? rec.stdout : null,
        stderr: typeof rec.stderr === "string" ? rec.stderr : null,
      });
    }
    return out;
  } catch {
    return [];
  }
}

/** Copy package-role profile_id onto rows that only the terminal carried. */
export function backfillStepProfileIds(steps: TrajectoryStep[]): TrajectoryStep[] {
  const byTurn = new Map<number, string>();
  for (const step of steps) {
    const ti = step.turn_index;
    if (typeof ti !== "number") continue;
    let pid =
      typeof step.profile_id === "string" && step.profile_id
        ? step.profile_id
        : "";
    if (!pid) {
      const meta = step.metadata;
      const raw =
        meta && typeof meta.profile_id === "string" ? meta.profile_id : "";
      if (raw) pid = raw;
    }
    if (pid) byTurn.set(ti, pid);
  }
  for (const step of steps) {
    if (typeof step.profile_id === "string" && step.profile_id) continue;
    const ti = step.turn_index;
    const pid = typeof ti === "number" ? byTurn.get(ti) : undefined;
    if (pid) step.profile_id = pid;
  }
  return steps;
}

function stringifyBounded(value: unknown): string {
  let out: string;
  if (typeof value === "string") {
    out = value;
  } else {
    try {
      out = JSON.stringify(value);
    } catch {
      out = String(value);
    }
  }
  if (out.length > MAX_STEP_CONTENT) {
    return out.slice(0, MAX_STEP_CONTENT) + "…[truncated]";
  }
  return out;
}

/** Parse one trajectory.jsonl body into viewer steps. */
export function parseTrajectoryJsonl(text: string): TrajectoryStep[] {
  const steps: TrajectoryStep[] = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    if (steps.length >= MAX_TRAJECTORY_STEPS) break;
    let raw = lines[i].trim();
    if (!raw) continue;
    if (raw.length > MAX_JSONL_LINE) raw = raw.slice(0, MAX_JSONL_LINE);
    let obj: unknown;
    try {
      obj = JSON.parse(raw);
    } catch {
      steps.push({ type: "parse_error", line: i + 1, content: raw.slice(0, 500) });
      continue;
    }
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
      steps.push({ type: "raw", line: i + 1, content: String(obj).slice(0, 500) });
      continue;
    }
    const rec = obj as Record<string, unknown>;
    const role = rec.role;
    const stepType =
      (typeof rec.type === "string" && rec.type) ||
      (role ? "turn" : "event");
    let content: string | null =
      rec.content != null ? stringifyBounded(rec.content) : null;
    const args = rec.args;
    const rawOutput = rec.raw_output;
    if (stepType === "tool_call" && content == null && args != null) {
      content = stringifyBounded(args);
    }
    if (stepType === "observation" && content == null && rawOutput != null) {
      content = stringifyBounded(rawOutput);
    }
    const meta = asObject(rec.metadata);
    steps.push({
      type: stepType,
      role: typeof role === "string" ? role : null,
      part: typeof rec.part === "string" ? rec.part : null,
      content,
      turn_index: typeof rec.turn_index === "number" ? rec.turn_index : null,
      session_id: typeof rec.session_id === "string" ? rec.session_id : null,
      source: typeof rec.source === "string" ? rec.source : null,
      stop_reason: typeof rec.stop_reason === "string" ? rec.stop_reason : null,
      ok: typeof rec.ok === "boolean" ? rec.ok : null,
      error: rec.error != null ? String(rec.error) : null,
      line: i + 1,
      usage:
        (asObject(rec.usage) as NonNullable<TrajectoryStep["usage"]> | null) ??
        null,
      extra: terminalExtra(rec),
      metadata: meta,
      tool_call_id:
        typeof rec.tool_call_id === "string" ? rec.tool_call_id : null,
      title: typeof rec.title === "string" ? rec.title : null,
      function_name:
        typeof rec.function_name === "string" ? rec.function_name : null,
      kind: typeof rec.kind === "string" ? rec.kind : null,
      status: typeof rec.status === "string" ? rec.status : null,
      inherited: rec.inherited === true,
      args: (args as TrajectoryStep["args"]) ?? null,
      raw_output: (rawOutput as TrajectoryStep["raw_output"]) ?? null,
      elapsed_ms:
        typeof rec.elapsed_ms === "number" && Number.isFinite(rec.elapsed_ms)
          ? rec.elapsed_ms
          : null,
      profile_id:
        typeof rec.profile_id === "string"
          ? rec.profile_id
          : meta && typeof meta.profile_id === "string"
            ? meta.profile_id
            : null,
      started_at: typeof rec.started_at === "string" ? rec.started_at : null,
      ended_at: typeof rec.ended_at === "string" ? rec.ended_at : null,
      outcome: typeof rec.outcome === "string" ? rec.outcome : null,
      option_id: typeof rec.option_id === "string" ? rec.option_id : null,
      policy: typeof rec.policy === "string" ? rec.policy : null,
    });
  }
  return backfillStepProfileIds(steps);
}
