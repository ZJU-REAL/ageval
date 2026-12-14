import { Navigate, useNavigate, useParams } from "react-router-dom";

import { BreadcrumbNav } from "@ageval/shared/components/breadcrumb";
import { LoadingState } from "@ageval/shared/components/empty-state";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { ReasonSelect } from "@ageval/shared/components/reason-select";
import { FileSplitPanel } from "@ageval/shared/components/trial/file-split-panel";

import { JobTasksTable } from "@/components/job-detail/job-tasks-table";
import { Shell } from "@/components/layout";
import { SnapshotShareControl } from "@/components/snapshot-share";
import { SuitePaceBoard } from "@/components/suite-pace-board";
import { useJobDetail } from "@/hooks/use-job-detail";
import { useDocumentTitle } from "@/lib/document-title";
import { jobsHome, taskHref } from "@/lib/routes";

export function JobDetailPage() {
  const { datasetKey = "", jobId = "" } = useParams();
  const navigate = useNavigate();
  useDocumentTitle(jobId || "Job");

  const detail = useJobDetail(datasetKey, jobId);
  const { job, tasks, chartTasks, error, ready } = detail;

  if (ready && !error && job?.source_kind === "single" && tasks.length === 1) {
    return <Navigate to={taskHref(datasetKey, jobId, tasks[0])} replace />;
  }

  return (
    <Shell>
      <div className="space-y-4 pb-6">
        <BreadcrumbNav
          items={[
            { label: "Jobs", href: jobsHome(datasetKey) },
            { label: jobId, href: null },
          ]}
        />

        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="font-mono text-2xl font-semibold tracking-tight text-ink">{jobId}</h1>
            {job && (
              <p className="text-xs text-mute mt-1 flex flex-wrap items-center gap-x-1.5">
                {job.agent_label ? <span>{job.agent_label}</span> : null}
                {job.model_label ? (
                  <>
                    {job.agent_label ? <span aria-hidden>/</span> : null}
                    <ModelLabel
                      value={job.model_label}
                      effort={job.reasoning_effort}
                      fork={job.fork}
                      replay={job.replay}
                    />
                  </>
                ) : null}
                {job.dataset_ref ? (
                  <>
                    {job.agent_label || job.model_label ? (
                      <span aria-hidden>/</span>
                    ) : null}
                    <span>{job.dataset_ref}</span>
                  </>
                ) : null}
              </p>
            )}
          </div>
          <div className="flex flex-wrap items-start justify-end gap-2">
            {job && job.source_kind !== "single" ? (
              <SnapshotShareControl jobId={jobId} />
            ) : null}
            <ReasonSelect
              value={detail.reason}
              reasons={detail.reasonOptions}
              onChange={detail.onReasonChange}
            />
          </div>
        </div>

        {job && job.source_kind !== "single" && ready ? (
          <SuitePaceBoard
            tasks={chartTasks}
            onOpenTask={(taskId) => {
              const task = chartTasks.find((row) => row.task_id === taskId);
              if (!task) return;
              const status = (task.status || "").toUpperCase();
              if (status === "PENDING" || status === "RUNNING") return;
              navigate(taskHref(datasetKey, jobId, task));
            }}
          />
        ) : null}

        {!ready ? (
          <LoadingState label="Loading tasks" />
        ) : (
          <JobTasksTable
            datasetKey={datasetKey}
            jobId={jobId}
            job={job}
            tasks={tasks}
            error={error}
            sortKey={detail.sortKey}
            sortDir={detail.sortDir}
            onSort={detail.onSort}
            page={detail.page}
            pageSize={detail.pageSize}
            total={detail.total}
            onPageChange={detail.setPage}
            onNavigate={(href) => navigate(href)}
          />
        )}

        {detail.overlayPrefixes.length ? (
          <section className="space-y-2">
            <h2 className="font-serif text-lg font-bold tracking-[-0.02em] text-ink">Published files</h2>
            <p className="text-xs text-mute">
              Declared <code className="font-mono">overlays:</code> from this
              job binding. Files are read from the opened Dataset root.
            </p>
            <div className="blob-panel overflow-hidden">
              <FileSplitPanel
                tree={detail.overlayTree}
                treeLoading={detail.overlayTreeLoading}
                selectedPath={detail.overlayPath}
                onSelect={detail.setOverlayPath}
                fileContent={detail.overlayContent}
                fileLoading={detail.overlayFileLoading}
                fileNote={detail.overlayNote}
              />
            </div>
          </section>
        ) : null}
      </div>
    </Shell>
  );
}
