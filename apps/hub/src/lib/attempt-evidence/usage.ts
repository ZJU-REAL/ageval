/** Duration, latency, token count, and actor usage formatting helpers. */

import type { Trial, TrialActor } from "@ageval/shared/lib/trial-types";

export function asFiniteNumber(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return value;
}

export function asInt(value: unknown): number | null {
  const n = asFiniteNumber(value);
  if (n == null || !Number.isInteger(n)) return null;
  return n;
}

export function durationFromPhaseTiming(
  phaseTiming: Trial["phase_timing"],
): string | null {
  if (!phaseTiming || typeof phaseTiming.total_ms !== "number") return null;
  const ms = phaseTiming.total_ms;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const totalS = ms / 1000;
  if (totalS < 60) {
    if (totalS < 10) return `${totalS.toFixed(1)}s`;
    return `${Math.round(totalS)}s`;
  }
  const minutes = Math.floor(totalS / 60);
  const seconds = Math.round(totalS - minutes * 60);
  if (seconds === 60) return `${minutes + 1}m`;
  return seconds
    ? `${minutes}m ${String(seconds).padStart(2, "0")}s`
    : `${minutes}m`;
}

/** Started / duration from an Attempt `summary.json` (same source as job detail). */
export function clockFromSummaryJson(text: string): {
  started: string | null;
  duration: string | null;
} {
  try {
    const data = JSON.parse(text) as {
      phase_timing?: Trial["phase_timing"] | { started_at?: unknown };
    };
    const raw = data.phase_timing;
    const phase =
      raw && typeof raw === "object" ? (raw as Trial["phase_timing"]) : null;
    const started =
      phase && typeof phase.started_at === "string" && phase.started_at.trim()
        ? phase.started_at.trim()
        : null;
    return { started, duration: durationFromPhaseTiming(phase) };
  } catch {
    return { started: null, duration: null };
  }
}

export function formatLatencyMs(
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

function fmtCost(amount: number): string {
  if (amount === 0) return "0";
  return Number(amount).toPrecision(4).replace(/\.?0+$/, "");
}

export function summarizeUsage(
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
    extra.cost && typeof extra.cost === "object" && !Array.isArray(extra.cost)
      ? (extra.cost as Record<string, unknown>)
      : fields.cost &&
          typeof fields.cost === "object" &&
          !Array.isArray(fields.cost)
        ? (fields.cost as Record<string, unknown>)
        : null;
  if (costAmount == null && costRaw) {
    costAmount = asFiniteNumber(costRaw.amount);
    if (typeof costRaw.currency === "string" && costRaw.currency.trim()) {
      costCurrency = costRaw.currency.trim();
    }
  }

  const contextRaw =
    extra.context &&
    typeof extra.context === "object" &&
    !Array.isArray(extra.context)
      ? (extra.context as Record<string, unknown>)
      : fields.context &&
          typeof fields.context === "object" &&
          !Array.isArray(fields.context)
        ? (fields.context as Record<string, unknown>)
        : null;
  const contextUsed = asInt(contextRaw?.used) ?? asInt(fields.used);
  const contextSize = asInt(contextRaw?.size) ?? asInt(fields.size);

  let cacheHitRate: number | null = null;
  if (inp != null && cachedRead != null && inp > 0) {
    if (cachedRead <= inp) {
      cacheHitRate = cachedRead / inp;
    } else {
      const denom =
        inp + cachedRead + (cachedWrite && cachedWrite > 0 ? cachedWrite : 0);
      cacheHitRate = denom > 0 ? cachedRead / denom : null;
    }
  }

  if (
    inp == null &&
    outp == null &&
    costAmount == null &&
    contextUsed == null &&
    contextSize == null
  ) {
    return null;
  }

  const parts: string[] = [];
  if (inp != null || outp != null) {
    parts.push(
      `in ${inp != null ? fmtTokenCount(inp) : "-"} / out ${outp != null ? fmtTokenCount(outp) : "-"}`,
    );
  }
  if (cacheHitRate != null) {
    parts.push(
      `cache ${Math.round(Math.max(0, Math.min(1, cacheHitRate)) * 100)}%`,
    );
  }
  if (costAmount != null) {
    const cur = (costCurrency || "").toUpperCase();
    parts.push(
      cur === "" || cur === "USD"
        ? `$${fmtCost(costAmount)}`
        : `${fmtCost(costAmount)} ${cur}`,
    );
  }

  return {
    input_tokens: inp,
    output_tokens: outp,
    total_tokens: total,
    cached_read_tokens: cachedRead,
    cache_hit_rate: cacheHitRate,
    cost_amount: costAmount,
    cost_currency: costCurrency,
    context_used: contextUsed,
    context_size: contextSize,
    label: parts.length ? parts.join(" · ") : null,
  };
}
