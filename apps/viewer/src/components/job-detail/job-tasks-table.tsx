import type {
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
} from "react";

import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { ModelLabel } from "@ageval/shared/components/model-label";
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
import { reasonText } from "@ageval/shared/lib/reason";
import { formatScore } from "@ageval/shared/lib/utils";

import type { Job, TaskRow } from "@/lib/api";
import { taskHref, taskRunIds } from "@/lib/routes";

export function JobTasksTable({
  datasetKey,
  jobId,
  job,
  tasks,
  error,
  sortKey,
  sortDir,
  onSort,
  page,
  pageSize,
  total,
  onPageChange,
  onNavigate,
}: {
  datasetKey: string;
  jobId: string;
  job: Job | null;
  tasks: TaskRow[];
  error: string | null;
  sortKey: string | null;
  sortDir: SortDir;
  onSort: (key: string) => void;
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (nextPage: number) => void;
  onNavigate: (href: string) => void;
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
    <>
      <div className="blob-panel overflow-x-auto">
        <Table
          wrapClassName="overflow-visible"
          className="w-max min-w-full table-fixed border-separate border-spacing-0"
        >
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead className="w-[16rem] max-w-[16rem]">
                {head("task_id", "Task")}
              </TableHead>
              <TableHead className="w-[12rem] max-w-[12rem]">
                {head("agent_label", "Harness")}
              </TableHead>
              <TableHead className="w-[16rem] max-w-[16rem]">
                {head("model_label", "Model")}
              </TableHead>
              <TableHead className="w-[8rem]">{head("score", "Avg Reward")}</TableHead>
              <TableHead className="w-[6rem]">Trials</TableHead>
              <TableHead className="w-[6rem]">Errors</TableHead>
              <TableHead className="w-[8rem]">Avg Duration</TableHead>
              <TableHead className="w-[16rem] max-w-[16rem]">Reason</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {error && (
              <TableRow>
                <TableCell colSpan={8} className="text-center text-error py-10">
                  {error}
                </TableCell>
              </TableRow>
            )}
            {!error && tasks.length === 0 ? (
              <TableRow>
                <TableCell colSpan={8} className="py-10 text-center text-mute">
                  No matches
                </TableCell>
              </TableRow>
            ) : null}
            {!error &&
              tasks.map((t) => {
                const statusUpper = (t.status || "").toUpperCase();
                // Planned-but-unrun (and still-running) tasks have no
                // attempt yet: placeholder rows, muted, navigate nowhere.
                const isPlaceholder =
                  statusUpper === "PENDING" || statusUpper === "RUNNING";
                const isErr = statusUpper === "ERROR" || Boolean(t.error);
                const href = taskHref(datasetKey, jobId, t);
                const trialCount = t.n ?? taskRunIds(t).length;
                const navProps = isPlaceholder
                  ? {}
                  : {
                      tabIndex: 0,
                      role: "link" as const,
                      onClick: (e: ReactMouseEvent<HTMLTableRowElement>) => {
                        const el = e.target as HTMLElement;
                        if (el.closest("button, [role='button']")) return;
                        onNavigate(href);
                      },
                      onKeyDown: (e: ReactKeyboardEvent<HTMLTableRowElement>) => {
                        const el = e.target as HTMLElement;
                        if (el.closest("button, [role='button']")) return;
                        if (e.key === "Enter") {
                          onNavigate(href);
                        }
                      },
                    };
                return (
                  <TableRow
                    key={t.task_id}
                    className={isPlaceholder ? "text-mute" : "cursor-pointer"}
                    aria-disabled={isPlaceholder || undefined}
                    {...navProps}
                  >
                    <TableCell className="max-w-[16rem] font-medium">
                      <TruncateTip
                        className="block w-full max-w-[16rem]"
                        text={t.task_id}
                        copyable
                      />
                    </TableCell>
                    <TableCell className="max-w-[12rem]">
                      <HarnessLabel
                        className="max-w-full"
                        value={isPlaceholder ? null : t.agent_label || job?.agent_label}
                      />
                    </TableCell>
                    <TableCell className="max-w-[16rem]">
                      <ModelLabel
                        className="max-w-full"
                        value={isPlaceholder ? null : t.model_label || job?.model_label}
                        effort={
                          isPlaceholder ? null : t.reasoning_effort || job?.reasoning_effort
                        }
                        fork={isPlaceholder ? null : job?.fork}
                        replay={isPlaceholder ? null : job?.replay}
                      />
                    </TableCell>
                    <TableCell className="tabular">
                      {isPlaceholder ? "-" : formatScore(t.score)}
                    </TableCell>
                    <TableCell className="tabular">
                      {isPlaceholder ? "-" : trialCount || 1}
                    </TableCell>
                    <TableCell className="tabular">
                      {isPlaceholder ? "-" : isErr || statusUpper === "ERROR" ? 1 : 0}
                    </TableCell>
                    <TableCell className="text-mute">
                      {isPlaceholder ? "-" : t.duration || "-"}
                    </TableCell>
                    <TableCell
                      className={
                        isPlaceholder
                          ? "max-w-[16rem] text-mute"
                          : reasonText(t) && statusUpper === "ERROR"
                            ? "max-w-[16rem] text-error"
                            : "max-w-[16rem] text-body"
                      }
                    >
                      <TruncateTip
                        className="block w-full max-w-[16rem]"
                        text={
                          isPlaceholder
                            ? statusUpper === "RUNNING"
                              ? "RUNNING"
                              : "PENDING"
                            : reasonText(t) || "-"
                        }
                      />
                    </TableCell>
                  </TableRow>
                );
              })}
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
    </>
  );
}
