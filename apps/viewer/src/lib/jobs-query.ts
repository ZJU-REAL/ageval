import { compareValues, type SortDir } from "@ageval/shared/components/sortable-head";
import type { ChartSuite } from "@ageval/shared/lib/leaderboard-charts";

import type { Job } from "@/lib/api";
import type { JobPref } from "@/lib/job-prefs";
import { jobDisplayName } from "@/lib/routes";

type JobSortKey =
  | "job_name"
  | "agent_label"
  | "model_label"
  | "pass_rate"
  | "result"
  | "environment"
  | "started"
  | "trials_total";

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

export const JOB_FILTER_KEYS = ["kind", "source", "agent", "model", "chart", "axis"] as const;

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

export type JobFilterOptions = {
  kindOptions: string[];
  sourceOptions: string[];
  showSourceFilter: boolean;
  agentOptions: string[];
  modelOptions: string[];
};

export function deriveJobFilterOptions(
  jobs: Job[],
  selected: { kind: JobKindFilter; source: string; agent: string; model: string },
): JobFilterOptions {
  const kinds = Array.from(
    new Set(jobs.map((j) => (j.source_kind === "single" ? "single" : "suite"))),
  ).sort();
  const sources = Array.from(
    new Set(
      jobs
        .filter((j) => j.source_kind === "single")
        .map((j) => j.task_id || "")
        .filter(Boolean),
    ),
  ).sort();
  const showSourceFilter =
    selected.kind !== "suite" && (sources.length > 0 || selected.source !== "all");
  const sourceOptions =
    selected.source !== "all" && !sources.includes(selected.source)
      ? [...sources, selected.source].sort()
      : sources;
  const agents = Array.from(
    new Set(jobs.map((j) => j.agent_label).filter(Boolean) as string[]),
  ).sort();
  const models = Array.from(
    new Set(jobs.map((j) => j.model_label).filter(Boolean) as string[]),
  ).sort();
  const agentOptions =
    selected.agent !== "all" && !agents.includes(selected.agent)
      ? [...agents, selected.agent].sort()
      : agents;
  const modelOptions =
    selected.model !== "all" && !models.includes(selected.model)
      ? [...models, selected.model].sort()
      : models;
  const kindOptions =
    selected.kind !== "all" && !kinds.includes(selected.kind)
      ? [...kinds, selected.kind].sort()
      : kinds;

  return {
    kindOptions,
    sourceOptions,
    showSourceFilter,
    agentOptions,
    modelOptions,
  };
}

function sortValue(job: Job, key: JobSortKey) {
  if (key === "result") return job.mean_score ?? job.result;
  if (key === "pass_rate") return job.pass_rate;
  if (key === "trials_total") return job.trials_total;
  if (key === "job_name") return jobDisplayName(job);
  return job[key];
}

export function filterAndSortJobs(
  jobs: Job[],
  args: {
    query: string;
    kind: JobKindFilter;
    source: string;
    showSourceFilter: boolean;
    agent: string;
    model: string;
    sortKey: string | null;
    sortDir: SortDir;
    prefs: Record<string, JobPref>;
  },
): Job[] {
  const query = args.query.trim().toLowerCase();
  const matched = jobs.filter((j) => {
    const rowKind = j.source_kind === "single" ? "single" : "suite";
    if (args.kind !== "all" && rowKind !== args.kind) return false;
    if (args.showSourceFilter && args.source !== "all" && (j.task_id || "") !== args.source) {
      return false;
    }
    if (args.agent !== "all" && (j.agent_label || "") !== args.agent) return false;
    if (args.model !== "all" && (j.model_label || "") !== args.model) return false;
    if (!query) return true;
    const hay = [
      jobDisplayName(j),
      j.job_name,
      j.source,
      j.source_kind,
      j.dataset_ref,
      j.job_id,
      j.task_id,
      j.agent_label,
      j.model_label,
      j.environment,
      args.prefs[j.job_id]?.note,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return hay.includes(query);
  });

  return [...matched].sort((a, b) => {
    const pin =
      Number(Boolean(args.prefs[b.job_id]?.pinned)) -
      Number(Boolean(args.prefs[a.job_id]?.pinned));
    if (pin !== 0) return pin;
    if (!args.sortKey || !args.sortDir) return 0;
    const key = args.sortKey as JobSortKey;
    return compareValues(sortValue(a, key), sortValue(b, key), args.sortDir);
  });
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
