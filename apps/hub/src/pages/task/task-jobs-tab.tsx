import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ListPager } from "@/components/list-pager";
import { TASK_PAGE_SIZE } from "@/lib/api";
import { harnessHref, modelCatalogHref } from "@/lib/links";
import { CommandStrip } from "@ageval/shared/components/command-strip";
import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { ReasonSelect } from "@ageval/shared/components/reason-select";
import {
  SortableHead,
  sortRows,
  useTableSort,
} from "@ageval/shared/components/sortable-head";
import { ErrorInfo } from "@ageval/shared/components/trial/error-info";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";
import { distinctReasons, reasonText } from "@ageval/shared/lib/reason";
import { cn, formatDate, formatScore } from "@ageval/shared/lib/utils";

const JOB_OPTIONAL_COLUMNS = [
  { id: "dataset", label: "Dataset" },
  { id: "environment", label: "Environment" },
  { id: "time", label: "Time" },
] as const;
const JOB_OPTIONAL_IDS = JOB_OPTIONAL_COLUMNS.map((col) => col.id);
const JOB_OPTIONAL_DEFAULT: typeof JOB_OPTIONAL_IDS = ["environment", "time"];

export type TaskJobRow = {
  job_id: string;
  job_kind: "suite" | "attempt";
  status?: string | null;
  score?: number | null;
  agent_label?: string;
  model_label?: string;
  fork?: {
    parent_attempt_id?: string;
    checkpoint_seq?: number | null;
    source_model?: string;
    continuation_model?: string;
  } | null;
  replay?: {
    parent_attempt_id: string;
    status?: string | null;
    field?: string | null;
    ordinal?: number | null;
    artifact_id?: string | null;
    first_divergence?: {
      field?: string | null;
      ordinal?: number | null;
      artifact_id?: string | null;
    } | null;
  } | null;
  reasoning_effort?: string;
  environment?: string | null;
  created_at?: number | string;
  run_id?: string | null;
  has_attempt_content?: boolean;
  dataset_ref?: string | null;
  error?:
    | string
    | { phase?: string | null; title?: string; message?: string }
    | null;
  limit?: string | null;
};

function jobColumnValue(row: TaskJobRow, key: string): unknown {
  switch (key) {
    case "job_id":
      return row.job_id || "";
    case "dataset":
      return row.dataset_ref || "";
    case "status":
      return row.status || "";
    case "score":
      return row.score ?? null;
    case "agent_label":
      return row.agent_label || "";
    case "model_label":
      return row.model_label || "";
    case "environment":
      return row.environment || "";
    case "time":
      return (
        Date.parse(String(row.created_at ?? "")) || Number(row.created_at) || 0
      );
    default:
      return null;
  }
}

function compareTaskJobs(a: TaskJobRow, b: TaskJobRow): number {
  const left =
    Date.parse(String(a.created_at ?? "")) || Number(a.created_at) || 0;
  const right =
    Date.parse(String(b.created_at ?? "")) || Number(b.created_at) || 0;
  return right - left;
}

export function TaskJobsTab({
  datasetId,
  taskId,
  jobs,
  jobsLoading,
  jobOffset,
  onJobOffsetChange,
}: {
  datasetId: string;
  taskId: string;
  jobs: TaskJobRow[];
  jobsLoading: boolean;
  jobOffset: number;
  onJobOffsetChange: (next: number) => void;
}) {
  const navigate = useNavigate();
  const [jobReason, setJobReason] = useState("all");
  const [jobColumns, setJobColumns] = useTableColumns(
    "ageval.hub.columns.task-jobs",
    JOB_OPTIONAL_IDS,
    JOB_OPTIONAL_DEFAULT,
  );
  const jobSort = useTableSort("time", "desc");

  useEffect(() => {
    if (
      jobSort.sortKey === "dataset" ||
      jobSort.sortKey === "environment" ||
      jobSort.sortKey === "time"
    ) {
      if (!jobColumns.includes(jobSort.sortKey)) {
        jobSort.setSortKey(null);
        jobSort.setSortDir(null);
      }
    }
  }, [jobColumns, jobSort.sortKey, jobSort.setSortKey, jobSort.setSortDir]);

  const jobReasons = useMemo(() => distinctReasons(jobs, reasonText), [jobs]);
  const filteredJobs = useMemo(
    () =>
      jobReason === "all"
        ? jobs
        : jobs.filter((row) => reasonText(row) === jobReason),
    [jobs, jobReason],
  );
  const sortedJobs = useMemo(
    () =>
      sortRows(
        filteredJobs,
        jobSort.sortKey,
        jobSort.sortDir,
        jobColumnValue,
        compareTaskJobs,
      ),
    [filteredJobs, jobSort.sortKey, jobSort.sortDir],
  );
  const pagedJobs = useMemo(
    () => sortedJobs.slice(jobOffset, jobOffset + TASK_PAGE_SIZE),
    [sortedJobs, jobOffset],
  );

  function onJobSort(key: string) {
    jobSort.onSort(key);
    if (jobOffset > 0) onJobOffsetChange(0);
  }

  function jobHead(key: string, label: string) {
    return (
      <SortableHead
        label={label}
        active={jobSort.sortKey === key}
        dir={jobSort.sortKey === key ? jobSort.sortDir : null}
        onClick={() => onJobSort(key)}
      />
    );
  }

  if (jobsLoading && jobs.length === 0) {
    return <p className="text-sm text-mute">Loading jobs…</p>;
  }
  if (jobs.length === 0) {
    return (
      <div className="blob-panel p-6 space-y-3">
        <p className="text-sm text-ink font-medium">No Jobs for this task</p>
        <p className="text-sm text-mute">
          Upload a standalone Attempt after{" "}
          <code className="font-mono">ageval run --task</code>, or a suite after
          a full dataset run. Add{" "}
          <code className="font-mono">--with-attempts</code> on suite upload
          when you want the row to open evidence.
        </p>
        <CommandStrip command="ageval results upload <dataset-root> --run <attempt-id> --public" />
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="text-xs text-mute">
          Each row is a standalone Attempt or this task inside a suite run.
          Click a row with full evidence to open the detail view. Grey rows are
          summary-only. Click headers to sort.
        </p>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <ReasonSelect
            value={jobReason}
            reasons={jobReasons}
            onChange={(next) => {
              setJobReason(next);
              if (jobOffset > 0) onJobOffsetChange(0);
            }}
          />
          <TableColumnPicker
            options={JOB_OPTIONAL_COLUMNS}
            value={jobColumns}
            onChange={setJobColumns}
            ariaLabel="Optional job columns"
          />
        </div>
      </div>
      <div className="blob-panel overflow-hidden">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead>{jobHead("job_id", "Job")}</TableHead>
              {jobColumns.includes("dataset") ? (
                <TableHead>{jobHead("dataset", "Dataset")}</TableHead>
              ) : null}
              <TableHead>{jobHead("status", "Status")}</TableHead>
              <TableHead>Reason</TableHead>
              <TableHead>{jobHead("score", "Score")}</TableHead>
              <TableHead>{jobHead("agent_label", "Harness")}</TableHead>
              <TableHead>{jobHead("model_label", "Model")}</TableHead>
              {jobColumns.includes("environment") ? (
                <TableHead>{jobHead("environment", "Environment")}</TableHead>
              ) : null}
              {jobColumns.includes("time") ? (
                <TableHead>{jobHead("time", "Time")}</TableHead>
              ) : null}
            </TableRow>
          </TableHeader>
          <TableBody>
            {pagedJobs.map((j) => {
              const canOpen =
                Boolean(j.has_attempt_content) && Boolean(j.run_id);
              const evidenceHref =
                canOpen && j.run_id
                  ? `/datasets/${encodeURIComponent(datasetId)}/tasks/${encodeURIComponent(taskId)}/attempts/${encodeURIComponent(j.run_id)}`
                  : null;
              return (
                <TableRow
                  key={`${j.job_kind}:${j.job_id}`}
                  className={cn(
                    canOpen && "cursor-pointer",
                    !canOpen && "opacity-70",
                  )}
                  onClick={(e) => {
                    if (!evidenceHref) return;
                    const el = e.target as HTMLElement;
                    if (el.closest("button, [role='button']")) return;
                    navigate(evidenceHref);
                  }}
                  onKeyDown={(e) => {
                    if (!evidenceHref) return;
                    const el = e.target as HTMLElement;
                    if (el.closest("button, [role='button']")) return;
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      navigate(evidenceHref);
                    }
                  }}
                  tabIndex={canOpen ? 0 : undefined}
                  role={canOpen ? "link" : undefined}
                >
                  <TableCell>
                    <TruncateTip text={j.job_id} copyable />
                    {!canOpen ? (
                      <span className="ml-2 text-[11px] text-mute font-sans">
                        summary only
                      </span>
                    ) : null}
                  </TableCell>
                  {jobColumns.includes("dataset") ? (
                    <TableCell className="text-body">
                      {j.dataset_ref || "-"}
                    </TableCell>
                  ) : null}
                  <TableCell>
                    <span className="inline-flex items-center gap-1.5">
                      <span
                        className={
                          (j.status || "").toUpperCase() === "ERROR"
                            ? "text-error"
                            : undefined
                        }
                      >
                        {j.status || "-"}
                      </span>
                      {(j.status || "").toUpperCase() === "ERROR" ? (
                        <ErrorInfo error={j.error} />
                      ) : null}
                    </span>
                  </TableCell>
                  <TableCell
                    className={
                      reasonText(j) &&
                      (j.status || "").toUpperCase() === "ERROR"
                        ? "text-error"
                        : "text-body"
                    }
                  >
                    {reasonText(j) || "-"}
                  </TableCell>
                  <TableCell className="tabular-nums">
                    {formatScore(j.score)}
                  </TableCell>
                  <TableCell className="text-body">
                    <HarnessLabel
                      value={j.agent_label}
                      to={harnessHref(j.agent_label)}
                    />
                  </TableCell>
                  <TableCell>
                    <ModelLabel
                      value={j.model_label}
                      effort={j.reasoning_effort}
                      to={modelCatalogHref(j.model_label)}
                      fork={j.fork}
                      replay={j.replay}
                    />
                  </TableCell>
                  {jobColumns.includes("environment") ? (
                    <TableCell>{j.environment || "-"}</TableCell>
                  ) : null}
                  {jobColumns.includes("time") ? (
                    <TableCell className="text-mute tabular">
                      {j.created_at != null && j.created_at !== ""
                        ? formatDate(j.created_at)
                        : "-"}
                    </TableCell>
                  ) : null}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
      <ListPager
        offset={jobOffset}
        limit={TASK_PAGE_SIZE}
        total={sortedJobs.length}
        busy={jobsLoading}
        onOffset={onJobOffsetChange}
      />
      {jobs.some((j) => !j.has_attempt_content) ? (
        <div className="rounded-[14px] border border-dashed border-hairline/70 bg-canvas p-4 space-y-2">
          <p className="text-sm text-body">
            Some rows have summary only. Upload full Attempt trees to enable the
            evidence browser:
          </p>
          <CommandStrip command="ageval results upload-suite <dataset-root> --suite-run <id> --with-attempts" />
          <p className="text-xs text-mute">
            Or backfill one run:{" "}
            <code className="font-mono">
              ageval results upload &lt;db&gt; --run &lt;run_id&gt;
            </code>
          </p>
        </div>
      ) : null}
    </div>
  );
}
