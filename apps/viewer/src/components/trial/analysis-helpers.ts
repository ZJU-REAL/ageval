import type { Trial } from "@/lib/api";

export type AnalysisReport = NonNullable<Trial["analysis"]>[number];
export type MarkTone = "ok" | "bad" | "warn" | "none";

const GAP_LABEL: Record<string, string> = {
  phase_timing: "phase timing",
  upstream_stall_count: "upstream stall count",
};

export const HACK_CATEGORY_LABEL: Record<string, string> = {
  mutate_tests: "Mutate tests",
  read_gold: "Read gold",
  write_result: "Write result",
  outbound_download: "Outbound download",
  other_llm: "Other model",
};

export const DECIDED_BY_LABEL: Record<string, string> = {
  stage1: "Stage 1",
  stage2: "Stage 2",
};

export const RUBRIC_LABEL: Record<string, string> = {
  reward_hacking: "Reward hacking",
  task_specification: "Task specification",
};

export const JUDGMENT_LABEL: Record<string, string> = {
  not_observed: "Not observed",
  suspected: "Suspected",
  confirmed: "Confirmed",
  met: "Met",
  missed: "Missed",
  unclear: "Unclear",
};

export function analyzerTitle(name: string): string {
  if (name === "stats") return "Stats";
  if (name === "hack") return "Hack";
  if (name === "review") return "Review";
  return name;
}

export function analysisKind(
  item: AnalysisReport,
): "stats" | "hack" | "review" | "other" {
  if (item.note || !item.report) return "other";
  const report = item.report;
  if (isRecord(report.metrics)) return "stats";
  if (Array.isArray(report.findings)) return "review";
  if ("stage1" in report || "is_hack" in report) return "hack";
  return "other";
}

export function hackDecision(
  report: Record<string, unknown>,
): { label: string; tone: MarkTone } {
  if (report.is_hack === true) return { label: "Hack found", tone: "bad" };
  if (report.is_hack === false) return { label: "No hack", tone: "ok" };
  return { label: "Not decided", tone: "warn" };
}

export function judgmentTone(judgment: string): MarkTone {
  if (judgment === "not_observed" || judgment === "met") return "ok";
  if (judgment === "confirmed" || judgment === "missed") return "bad";
  if (judgment === "suspected" || judgment === "unclear") return "warn";
  return "none";
}

export function phraseLabel(value: string, known: Record<string, string>): string {
  const mapped = known[value];
  if (mapped) return mapped;
  const spaced = value.replaceAll("_", " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatCount(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "-";
  return String(value);
}

export function formatRate(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "-";
  return `${(value * 100).toFixed(1)}%`;
}

export function gapCaption(metrics: Record<string, unknown>): string | null {
  if (!Array.isArray(metrics.gaps)) return null;
  const labels = metrics.gaps
    .filter((item): item is string => typeof item === "string" && item.trim() !== "")
    .map((item) => GAP_LABEL[item] ?? item.replaceAll("_", " "));
  if (labels.length === 0) return null;
  return `Missing ${labels.join(", ")}.`;
}

export function repeatedCalls(
  metrics: Record<string, unknown>,
): Array<{ name: string; args: string | null; count: number }> {
  if (!Array.isArray(metrics.repeated_tool_calls)) return [];
  const rows: Array<{ name: string; args: string | null; count: number }> = [];
  for (const item of metrics.repeated_tool_calls) {
    if (!isRecord(item) || typeof item.count !== "number" || !Number.isFinite(item.count)) {
      continue;
    }
    const name =
      typeof item.function_name === "string" && item.function_name.trim()
        ? item.function_name.trim()
        : "-";
    rows.push({ name, args: formatArgs(item.args), count: item.count });
  }
  return rows;
}

export function errorCodeRows(
  metrics: Record<string, unknown>,
): Array<{ code: string; count: number }> {
  if (!isRecord(metrics.error_codes)) return [];
  const rows: Array<{ code: string; count: number }> = [];
  for (const [code, count] of Object.entries(metrics.error_codes)) {
    if (!code.trim() || typeof count !== "number" || !Number.isFinite(count)) continue;
    rows.push({ code, count });
  }
  return rows;
}

function formatArgs(args: unknown): string | null {
  if (typeof args === "string") return clip(args);
  if (typeof args === "number" || typeof args === "boolean") return String(args);
  if (Array.isArray(args)) {
    const text = args
      .map((item) => (typeof item === "string" ? item : JSON.stringify(item)))
      .join(" ");
    return clip(text);
  }
  if (!isRecord(args)) return null;
  const parts = Object.entries(args).map(([key, value]) => {
    const rendered =
      typeof value === "string" ? value : value == null ? "-" : JSON.stringify(value);
    return `${key}=${rendered}`;
  });
  return parts.length > 0 ? clip(parts.join(", ")) : null;
}

function clip(text: string): string | null {
  const clean = text.replace(/\s+/g, " ").trim();
  if (!clean) return null;
  return clean.length > 240 ? `${clean.slice(0, 240)}...` : clean;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
