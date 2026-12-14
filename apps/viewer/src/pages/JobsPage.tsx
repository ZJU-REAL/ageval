import { ListChecks } from "lucide-react";
import { useState } from "react";
import { Navigate, useNavigate, useParams } from "react-router-dom";

import { CommandStrip } from "@ageval/shared/components/command-strip";
import { EmptyState, LoadingState } from "@ageval/shared/components/empty-state";
import { LeaderboardPareto } from "@ageval/shared/components/leaderboard-pareto";
import { LeaderboardWaffle } from "@ageval/shared/components/leaderboard-waffle";
import { Button } from "@ageval/shared/components/ui/button";

import { DeleteJobDialog } from "@/components/delete-job-dialog";
import { JobNoteDialog } from "@/components/job-note-dialog";
import { JobsTable } from "@/components/jobs/jobs-table";
import { JobsToolbar } from "@/components/jobs/jobs-toolbar";
import { Shell } from "@/components/layout";
import { useJobsBoard } from "@/hooks/use-jobs-board";
import type { Job } from "@/lib/api";
import { useDocumentTitle } from "@/lib/document-title";
import { jobHref, jobPath, jobsHome, trialPath } from "@/lib/routes";
import { useReadySession } from "@/lib/session";

export function JobsPage() {
  const navigate = useNavigate();
  useDocumentTitle("Jobs");
  const { datasetKey: routeKey = "" } = useParams();
  const session = useReadySession();
  const board = useJobsBoard(routeKey, session.datasets);
  const [pendingDelete, setPendingDelete] = useState<Job[] | null>(null);
  const [pendingNote, setPendingNote] = useState<Job | null>(null);

  function openSuite(id: string | null) {
    if (!id) return;
    navigate(jobPath(board.datasetKey, id));
  }

  if (!board.datasetKey && session.datasets.length > 0) {
    return <Navigate to={jobsHome(session.datasets[0].key)} replace />;
  }

  return (
    <Shell>
      <div className="flex min-h-0 flex-1 flex-col">
        <JobsToolbar
          datasets={session.datasets}
          datasetKey={board.datasetKey}
          duplicateLabels={board.duplicateLabels}
          onDatasetChange={(next) => {
            const nextSearch = new URLSearchParams(board.searchParams);
            nextSearch.delete("page");
            const qs = nextSearch.toString();
            navigate({ pathname: jobsHome(next), search: qs ? `?${qs}` : "" });
          }}
          query={board.query}
          onQueryChange={board.setQuery}
          kind={board.kind}
          source={board.source}
          agent={board.agent}
          model={board.model}
          filterOptions={board.filterOptions}
          boardChart={board.boardChart}
          paretoAxis={board.paretoAxis}
          suiteChart={board.suiteChart}
          columnPickerValue={board.columnPickerValue}
          onColumnsChange={board.onColumnsChange}
          writeParam={board.writeParam}
          suiteFinished={board.suiteFinished}
          filteredCount={board.total}
          selectedCount={board.selectedCount}
          indexing={board.indexing}
          onDeleteSelected={() => {
            if (board.selectedVisible.length) setPendingDelete(board.selectedVisible);
          }}
        />

        {!board.datasetKey && !board.loading ? (
          <EmptyState
            icon={ListChecks}
            title={session.datasets.length === 0 ? "No datasets" : "Pick a dataset"}
            caption={
              session.datasets.length === 0
                ? "Jobs stay on one package."
                : "Choose a package to see its jobs."
            }
          />
        ) : board.loading ? (
          <LoadingState label="Loading jobs" />
        ) : board.error ? (
          <div className="blob-panel p-4 text-sm">
            <p className="text-error font-medium">Could not load jobs</p>
            <p className="mt-1 text-xs text-body">{board.error}</p>
          </div>
        ) : !board.hasAnyJobs && !board.hasActiveFilters ? (
          <EmptyState
            icon={ListChecks}
            title="No jobs yet"
            action={<CommandStrip command="ageval run <dataset>" />}
          />
        ) : board.filtered.length === 0 ? (
          <EmptyState
            icon={ListChecks}
            title="No matches"
            action={
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={board.clearFilters}
              >
                Clear search
              </Button>
            }
          />
        ) : board.suiteChart ? (
          board.boardChart === "waffle" ? (
            <LeaderboardWaffle
              suites={board.chartSuites}
              showCaption={false}
              onOpenSuite={openSuite}
              onOpenTrial={(suite, trial) => {
                if (trial.hasAttempt && trial.runId) {
                  navigate(
                    trialPath(
                      board.datasetKey,
                      suite.suite_run_id,
                      trial.taskId,
                      trial.runId,
                    ),
                  );
                  return;
                }
                openSuite(suite.suite_run_id);
              }}
              emptyTitle="No suite jobs"
              emptyBody="Suite jobs on this dataset show up here. Metrics are observational, not PASS."
            />
          ) : (
            <LeaderboardPareto
              suites={board.chartSuites}
              axis={board.paretoAxis}
              onOpenSuite={openSuite}
              emptyTitle="No suite jobs"
              emptyBody="Suite jobs on this dataset show up here. Metrics are observational, not PASS."
            />
          )
        ) : (
          <JobsTable
            jobs={board.filtered}
            columns={board.columns}
            showTrials={board.showTrials}
            sortKey={board.sortKey}
            sortDir={board.sortDir}
            onSort={board.onSort}
            selected={board.selected}
            allVisibleSelected={board.allVisibleSelected}
            someVisibleSelected={board.someVisibleSelected}
            onToggleOne={board.toggleOne}
            onToggleAllVisible={board.toggleAllVisible}
            prefFor={board.prefFor}
            onOpenJob={(job) => navigate(jobHref(board.datasetKey, job))}
            onTogglePin={(job) =>
              board.patchPref(job.job_id, {
                pinned: !board.prefFor(job.job_id).pinned,
              })
            }
            onOpenNote={setPendingNote}
            onRequestDelete={(job) => setPendingDelete([job])}
            page={board.page}
            pageSize={board.pageSize}
            total={board.total}
            onPageChange={board.setPage}
          />
        )}
      </div>
      {pendingNote ? (
        <JobNoteDialog
          job={pendingNote}
          initialNote={board.prefFor(pendingNote.job_id).note}
          onClose={() => setPendingNote(null)}
          onSave={(note) => {
            board.patchPref(pendingNote.job_id, { note });
            setPendingNote(null);
          }}
        />
      ) : null}
      {pendingDelete ? (
        <DeleteJobDialog
          jobs={pendingDelete}
          onClose={() => setPendingDelete(null)}
          onDeleted={(jobIds) => {
            board.removeDeleted(jobIds);
            setPendingDelete(null);
          }}
        />
      ) : null}
    </Shell>
  );
}
