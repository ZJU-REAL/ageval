import type { ChartSuite } from "@ageval/shared/lib/leaderboard-charts";

import type { Job, JobsFacets } from "@/lib/api";
import type { JobPref } from "@/lib/job-prefs";

export const JOB_OPTIONAL_COLUMNS = [
  { id: "environment", label: "Environment" },
  { id: "started", label: "Started" },
  { id: "duration", label: "Duration" },
  { id: "trials_total", label: "Trials" },
] as const;

export const JOB_OPTIONAL_IDS = JOB_OPTIONAL_COLUMNS.map((col) => col.id);
export type JobColumnId = (typeof JOB_OPTIONAL_IDS)[number];
export const JOB_OPTIONAL_DEFAULT: typeof JOB_OPTIONAL_IDS = [
  "environment",
  "started",
];

export const JOB_FILTER_KEYS = [
  "kind",
  "source",
  "agent",
  "model",
  "chart",
  "axis",
  "page",
] as const;

export const JOB_KIND_CHOICES = ["all", "single", "suite"] as const;
export type JobKindFilter = (typeof JOB_KIND_CHOICES)[number];

export const BOARD_CHART_CHOICES = ["table", "pareto", "waffle"] as const;
export type BoardChartMode = (typeof BOARD_CHART_CHOICES)[number];

export const PARETO_AXIS_CHOICES = ["cost", "tokens", "time"] as const;
export type ParetoAxis = (typeof PARETO_AXIS_CHOICES)[number];

export function readChoice<T extends string>(
  raw: string | null,
  allowed: readonly T[],
  fallback: T,
): T {
  if (raw && (allowed as readonly string[]).includes(raw)) return raw as T;
  return fallback;
}

export function readPageParam(raw: string | null): number {
  if (!raw) return 1;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed >= 1 ? parsed : 1;
}

export type JobFilterOptions = {
  kindOptions: string[];
  sourceOptions: string[];
  showSourceFilter: boolean;
  agentOptions: string[];
  modelOptions: string[];
};

function mergeSelected(values: readonly string[], selected: string): string[] {
  if (selected !== "all" && !values.includes(selected)) {
    return [...values, selected].sort();
  }
  return [...values];
}

export function deriveJobFilterOptions(
  facets: JobsFacets | null,
  jobs: Job[],
  selected: { kind: JobKindFilter; source: string; agent: string; model: string },
): JobFilterOptions {
  const kinds = facets
    ? facets.kind
    : Array.from(
        new Set(jobs.map((j) => (j.source_kind === "single" ? "single" : "suite"))),
      ).sort();
  const sources = facets
    ? facets.source
    : Array.from(
        new Set(
          jobs
            .filter((j) => j.source_kind === "single")
            .map((j) => j.task_id || "")
            .filter(Boolean),
        ),
      ).sort();
  const agents = facets
    ? facets.agent
    : Array.from(
        new Set(jobs.map((j) => j.agent_label).filter(Boolean) as string[]),
      ).sort();
  const models = facets
    ? facets.model
    : Array.from(
        new Set(jobs.map((j) => j.model_label).filter(Boolean) as string[]),
      ).sort();

  const showSourceFilter =
    selected.kind !== "suite" && (sources.length > 0 || selected.source !== "all");

  return {
    kindOptions: mergeSelected(kinds, selected.kind),
    sourceOptions: mergeSelected(sources, selected.source),
    showSourceFilter,
    agentOptions: mergeSelected(agents, selected.agent),
    modelOptions: mergeSelected(models, selected.model),
  };
}

export function orderPinnedJobs(
  jobs: Job[],
  prefs: Record<string, JobPref>,
): Job[] {
  if (!jobs.some((job) => prefs[job.job_id]?.pinned)) return jobs;
  const pinned: Job[] = [];
  const rest: Job[] = [];
  for (const job of jobs) {
    if (prefs[job.job_id]?.pinned) pinned.push(job);
    else rest.push(job);
  }
  return [...pinned, ...rest];
}

export function toChartSuites(jobs: Job[]): ChartSuite[] {
  return jobs.map((job) => ({
    suite_run_id: job.job_id,
    pass_rate: job.pass_rate,
    mean_score: job.mean_score,
    model_label: job.model_label,
    agent_label: job.agent_label,
    metrics: job.metrics,
    task_refs: job.task_refs,
  }));
}
