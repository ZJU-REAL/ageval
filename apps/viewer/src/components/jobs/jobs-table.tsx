import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { ScoreBar, ScoreRing } from "@ageval/shared/components/score-ring";
import { SortableHead, type SortDir } from "@ageval/shared/components/sortable-head";
import { Button } from "@ageval/shared/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { formatDate, formatScore, formatTrials } from "@ageval/shared/lib/utils";

import { JobCheck } from "@/components/job-check";
import { JobRowActions } from "@/components/job-row-actions";
import type { Job } from "@/lib/api";
import type { JobPref } from "@/lib/job-prefs";
import type { JobColumnId } from "@/lib/jobs-query";
import { jobDisplayName } from "@/lib/routes";

export function JobsTable({
  jobs,
  columns,
  showTrials,
  sortKey,
  sortDir,
  onSort,
  selected,
  allVisibleSelected,
  someVisibleSelected,
  onToggleOne,
  onToggleAllVisible,
  prefFor,
  onOpenJob,
  onTogglePin,
  onOpenNote,
  onRequestDelete,
  page,
  pageSize,
  total,
  onPageChange,
}: {
  jobs: Job[];
  columns: JobColumnId[];
  showTrials: boolean;
  sortKey: string | null;
  sortDir: SortDir;
  onSort: (key: string) => void;
  selected: Record<string, true>;
  allVisibleSelected: boolean;
  someVisibleSelected: boolean;
  onToggleOne: (jobId: string, next: boolean) => void;
  onToggleAllVisible: (next: boolean) => void;
  prefFor: (jobId: string) => JobPref;
  onOpenJob: (job: Job) => void;
  onTogglePin: (job: Job) => void;
  onOpenNote: (job: Job) => void;
  onRequestDelete: (job: Job) => void;
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (nextPage: number) => void;
}) {
  function head(key: string, label: string) {
    return (
      <SortableHead
        label={label}
        active={sortKey === key}
        dir={sortKey === key ? sortDir : null}
        onClick={() => onSort(key)}
      />
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="blob-panel min-h-0 flex-1 overflow-auto">
      <Table
        wrapClassName="overflow-visible"
        className="w-max min-w-full table-fixed border-separate border-spacing-0"
      >
        <TableHeader className="[&_th]:sticky [&_th]:top-0 [&_th]:z-10 [&_th]:bg-thead">
          <TableRow className="hover:bg-transparent">
            <TableHead className="w-8 pr-0">
              <JobCheck
                checked={allVisibleSelected}
                indeterminate={someVisibleSelected}
                label="Select all jobs"
                onChange={onToggleAllVisible}
              />
            </TableHead>
            <TableHead className="w-[16rem] max-w-[16rem]">
              {head("job_name", "Job Name")}
            </TableHead>
            <TableHead className="w-[12rem] max-w-[12rem]">
              {head("agent_label", "Harness")}
            </TableHead>
            <TableHead className="w-[16rem] max-w-[16rem]">
              {head("model_label", "Models")}
            </TableHead>
            <TableHead className="w-[8rem]">{head("pass_rate", "Pass rate")}</TableHead>
            <TableHead className="w-[10rem]">{head("result", "Mean score")}</TableHead>
            {columns.includes("environment") ? (
              <TableHead className="w-[8rem]">{head("environment", "Environment")}</TableHead>
            ) : null}
            {columns.includes("started") ? (
              <TableHead className="w-[11rem]">{head("started", "Started")}</TableHead>
            ) : null}
            {columns.includes("duration") ? (
              <TableHead className="w-[7rem]">Duration</TableHead>
            ) : null}
            {showTrials ? (
              <TableHead className="w-[6rem]">{head("trials_total", "Trials")}</TableHead>
            ) : null}
            <TableHead className="w-7 pl-0 pr-2">
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {jobs.map((job) => (
            <TableRow
              key={job.job_id}
              className="group cursor-pointer"
              onClick={(e) => {
                const el = e.target as HTMLElement;
                if (
                  el.closest(
                    "input, button, [role='button'], [role='menu'], [role='menuitem']",
                  )
                ) {
                  return;
                }
                onOpenJob(job);
              }}
              onKeyDown={(e) => {
                const el = e.target as HTMLElement;
                if (el.closest("input, button, [role='button']")) return;
                if (e.key === "Enter") {
                  onOpenJob(job);
                }
              }}
              tabIndex={0}
              role="link"
            >
              <TableCell className="w-8 pr-0">
                <JobCheck
                  checked={Boolean(selected[job.job_id])}
                  label={`Select ${jobDisplayName(job)}`}
                  onChange={(next) => onToggleOne(job.job_id, next)}
                />
              </TableCell>
              <TableCell className="max-w-[16rem] font-medium">
                <TruncateTip
                  className="block w-full max-w-[16rem]"
                  text={jobDisplayName(job)}
                  copyable
                />
              </TableCell>
              <TableCell className="max-w-[12rem]">
                <HarnessLabel className="max-w-full" value={job.agent_label} />
              </TableCell>
              <TableCell className="max-w-[16rem]">
                <ModelLabel
                  className="max-w-full"
                  value={job.model_label}
                  effort={job.reasoning_effort}
                  fork={job.fork}
                  replay={job.replay}
                />
              </TableCell>
              <TableCell className="tabular-nums">
                <ScoreRing value={job.pass_rate}>
                  {job.pass_rate == null
                    ? "-"
                    : `${(Number(job.pass_rate) * 100).toFixed(1)}%`}
                </ScoreRing>
              </TableCell>
              <TableCell className="tabular-nums">
                <ScoreBar value={job.mean_score ?? job.result}>
                  {formatScore(job.mean_score ?? job.result)}
                </ScoreBar>
              </TableCell>
              {columns.includes("environment") ? (
                <TableCell className="max-w-[10rem]">
                  <TruncateTip
                    className="block w-full max-w-[8rem]"
                    text={job.environment || "-"}
                  />
                </TableCell>
              ) : null}
              {columns.includes("started") ? (
                <TableCell className="tabular text-body">
                  {formatDate(job.started)}
                </TableCell>
              ) : null}
              {columns.includes("duration") ? (
                <TableCell className="text-mute">
                  {job.duration || "-"}
                </TableCell>
              ) : null}
              {showTrials ? (
                <TableCell className="tabular">
                  {formatTrials(job.trials_done, job.trials_total)}
                </TableCell>
              ) : null}
              <TableCell className="w-7 pl-0 pr-2 text-right">
                <JobRowActions
                  job={job}
                  pref={prefFor(job.job_id)}
                  onPin={() => onTogglePin(job)}
                  onNote={() => onOpenNote(job)}
                  onDelete={() => onRequestDelete(job)}
                />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      </div>
      {total > pageSize ? (
        <div className="flex items-center justify-end gap-2">
          <span className="text-sm tabular-nums text-body">
            {total === 0 ? 0 : (page - 1) * pageSize + 1}-{Math.min(page * pageSize, total)}
            <span className="text-mute"> of {total}</span>
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => onPageChange(Math.max(1, page - 1))}
          >
            Previous
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={page * pageSize >= total}
            onClick={() => onPageChange(page + 1)}
          >
            Next
          </Button>
        </div>
      ) : null}
    </div>
  );
}
