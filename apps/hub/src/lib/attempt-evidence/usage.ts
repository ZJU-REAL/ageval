/** Thin clock reader for canonical summary projections plus minimal legacy usage fallback. */

import type { TrialProjection } from "@ageval/shared/lib/evidence.gen";
import type { Trial, TrialActor } from "@ageval/shared/lib/trial-types";

export function isCanonicalProjection(raw: unknown): raw is TrialProjection {
  return (
    Boolean(raw) &&
    typeof raw === "object" &&
    !Array.isArray(raw) &&
    (raw as Record<string, unknown>).schema === "ageval.trial.projection/1"
  );
}

export function asFiniteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asInt(value: unknown): number | null {
  const n = asFiniteNumber(value);
  return n != null && Number.isInteger(n) ? n : null;
}

export function durationFromPhaseTiming(
  phaseTiming: Trial["phase_timing"],
): string | null {
  if (!phaseTiming || typeof phaseTiming.total_ms !== "number") return null;
  const ms = phaseTiming.total_ms;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const totalS = ms / 1000;
  if (totalS < 60) {
    return totalS < 10 ? `${totalS.toFixed(1)}s` : `${Math.round(totalS)}s`;
  }
  const minutes = Math.floor(totalS / 60);
  const seconds = Math.round(totalS - minutes * 60);
  if (seconds === 60) return `${minutes + 1}m`;
  return seconds
    ? `${minutes}m ${String(seconds).padStart(2, "0")}s`
    : `${minutes}m`;
}

/** Started / duration from an Attempt `summary.json` (prefers canonical projection). */
export function clockFromSummaryJson(text: string): {
  started: string | null;
  duration: string | null;
} {
  try {
    const data = JSON.parse(text) as {
      projection?: unknown;
      phase_timing?: Trial["phase_timing"] | { started_at?: unknown };
    };
    const rawPhase = data.phase_timing;
    const phase =
      rawPhase && typeof rawPhase === "object"
        ? (rawPhase as Trial["phase_timing"])
        : null;
    const phaseStarted =
      phase && typeof phase.started_at === "string" && phase.started_at.trim()
        ? phase.started_at.trim()
        : null;
    if (isCanonicalProjection(data.projection)) {
      return {
        started: data.projection.started || phaseStarted,
        duration: data.projection.duration || durationFromPhaseTiming(phase),
      };
    }
    return { started: phaseStarted, duration: durationFromPhaseTiming(phase) };
  } catch {
    return { started: null, duration: null };
  }
}

export function legacyFormatLatencyMs(
  total: number | undefined,
  nInv: number,
): string | null {
  if (total == null || Number.isNaN(total)) {
    return nInv > 0 ? `- (${nInv})` : null;
  }
  const sec = total / 1000;
  const label =
    sec >= 10
      ? `${Math.round(sec)}s`
      : sec >= 1
        ? `${sec.toFixed(1)}s`
        : `${Math.round(total)}ms`;
  return nInv > 0 ? `${label} (${nInv})` : label;
}

function fmtTokenCount(n: number): string {
  if (n >= 1_000_000) {
    const v = n / 1_000_000;
    return v === Math.trunc(v) ? `${v}M` : `${v.toFixed(1)}M`;
  }
  if (n >= 1000) {
    const v = n / 1000;
    return v === Math.trunc(v) ? `${v}K` : `${v.toFixed(1)}K`;
  }
  return String(n);
}

/** Minimal fallback for pre-existing archives sealed before `summary.projection`. */
export function legacySummarizeUsage(
  usage: Record<string, unknown> | null | undefined,
  extraRaw?: Record<string, unknown> | null,
): NonNullable<TrialActor["usage"]> | null {
  if (!usage && !extraRaw) return null;
  const extra =
    extraRaw && typeof extraRaw === "object" && !Array.isArray(extraRaw)
      ? extraRaw
      : {};
  const fields = usage ?? {};
  const inp =
    asInt(fields.prompt_tokens) ??
    asInt(fields.input_tokens) ??
    asInt(fields.inputTokens);
  const outp =
    asInt(fields.completion_tokens) ??
    asInt(fields.output_tokens) ??
    asInt(fields.outputTokens);
  const cachedRead =
    asInt(fields.cached_tokens) ??
    asInt(fields.cached_read_tokens) ??
    asInt(fields.cachedReadTokens) ??
    asInt(extra.cached_read_tokens);
  const cachedWrite =
    asInt(extra.cached_write_tokens) ??
    asInt(fields.cached_write_tokens) ??
    asInt(fields.cachedWriteTokens);
  const total =
    asInt(extra.total_tokens) ??
    asInt(fields.total_tokens) ??
    asInt(fields.totalTokens);

  let costAmount = asFiniteNumber(fields.cost_usd);
  let costCurrency: string | null = costAmount != null ? "USD" : null;
  const costRaw =
    (extra.cost && typeof extra.cost === "object" && !Array.isArray(extra.cost)
      ? (extra.cost as Record<string, unknown>)
      : null) ??
    (fields.cost &&
    typeof fields.cost === "object" &&
    !Array.isArray(fields.cost)
      ? (fields.cost as Record<string, unknown>)
      : null);
  if (costAmount == null && costRaw) {
    costAmount = asFiniteNumber(costRaw.amount);
    if (typeof costRaw.currency === "string" && costRaw.currency.trim()) {
      costCurrency = costRaw.currency.trim();
    }
  }

  const contextRaw =
    (extra.context &&
    typeof extra.context === "object" &&
    !Array.isArray(extra.context)
      ? (extra.context as Record<string, unknown>)
      : null) ??
    (fields.context &&
    typeof fields.context === "object" &&
    !Array.isArray(fields.context)
      ? (fields.context as Record<string, unknown>)
      : null);
  const contextUsed = asInt(contextRaw?.used) ?? asInt(fields.used);
  const contextSize = asInt(contextRaw?.size) ?? asInt(fields.size);

  if (
    inp == null &&
    outp == null &&
    costAmount == null &&
    contextUsed == null &&
    contextSize == null
  ) {
    return null;
  }

  let cacheRelation: "inclusion" | "disjoint" | null = null;
  let cacheHitRate: number | null = null;
  let displayInput = inp;
  if (inp != null && cachedRead != null && inp >= 0 && cachedRead >= 0) {
    if (cachedRead === 0 && inp > 0) {
      cacheRelation = "inclusion";
      cacheHitRate = 0;
    } else if (cachedRead > 0) {
      if (cachedRead <= inp && inp > 0) {
        cacheRelation = "inclusion";
        cacheHitRate = cachedRead / inp;
      } else {
        const denom =
          inp + cachedRead + (cachedWrite && cachedWrite > 0 ? cachedWrite : 0);
        if (denom > 0) {
          cacheRelation = "disjoint";
          cacheHitRate = cachedRead / denom;
          displayInput = denom;
        }
      }
    }
  }

  const parts: string[] = [];
  if (displayInput != null || outp != null) {
    parts.push(
      `in ${displayInput != null ? fmtTokenCount(displayInput) : "-"} / out ${outp != null ? fmtTokenCount(outp) : "-"}`,
    );
  }
  if (cacheHitRate != null) {
    parts.push(
      `cache ${Math.round(Math.max(0, Math.min(1, cacheHitRate)) * 100)}%`,
    );
  }
  if (costAmount != null) {
    const cur = (costCurrency || "").toUpperCase();
    const amt =
      costAmount === 0
        ? "0"
        : Number(costAmount).toPrecision(4).replace(/\.?0+$/, "");
    parts.push(cur === "" || cur === "USD" ? `$${amt}` : `${amt} ${cur}`);
  }

  return {
    input_tokens: inp,
    output_tokens: outp,
    total_tokens: total,
    cached_read_tokens: cachedRead,
    cached_write_tokens: cachedWrite,
    cache_hit_rate: cacheHitRate,
    cache_relation: cacheRelation,
    display_input_tokens: displayInput,
    cost_amount: costAmount,
    cost_currency: costCurrency,
    context_used: contextUsed,
    context_size: contextSize,
    label: parts.length ? parts.join(" · ") : null,
  };
}
