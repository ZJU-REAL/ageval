import { Link, useNavigate, useParams } from "react-router-dom";

import { BreadcrumbNav } from "@ageval/shared/components/breadcrumb";
import { CommandStrip } from "@ageval/shared/components/command-strip";
import { LoadingState } from "@ageval/shared/components/empty-state";
import { ActorsTable } from "@ageval/shared/components/trial/actors-table";
import { EvidenceTabs } from "@ageval/shared/components/trial/evidence-tabs";
import { OutcomeStrip } from "@ageval/shared/components/trial/outcome-strip";
import { PhaseTimingBar } from "@ageval/shared/components/trial/phase-timing-bar";
import { ReplayPanel } from "@ageval/shared/components/trial/replay-panel";
import { TrialHeader } from "@ageval/shared/components/trial/trial-header";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";

import { Shell } from "@/components/layout";
import { SnapshotShareControl } from "@/components/snapshot-share";
import { AnalysisPanel } from "@/components/trial/analysis-panel";
import { useTrialDetail } from "@/hooks/use-trial-detail";
import { jobPath, jobsHome, taskPath, trialPath } from "@/lib/routes";

export function TrialDetailPage() {
  const { datasetKey = "", jobId = "", taskId = "", runId = "" } = useParams();
  const navigate = useNavigate();
  const detail = useTrialDetail(datasetKey, jobId, taskId, runId);

  function goSibling(id: string | null) {
    if (!id) return;
    navigate(trialPath(datasetKey, jobId, taskId, id));
  }

  const {
    trial,
    job,
    siblingRunIds,
    result,
    runCommand,
    prevId,
    nextId,
    slotCurrentRunId,
    slotCurrentStartedAt,
    slotPrevious,
    error,
    loading,
    activeTab,
    setActiveTab,
    availableTabs,
    steps,
    trajNote,
    trajLoading,
    observationSteps,
    obsNote,
    obsLoading,
    loadScript,
    tree,
    treeGroups,
    treeLoading,
    selectedPath,
    setSelectedPath,
    fileContent,
    fileNote,
    fileLoading,
  } = detail;

  return (
    <Shell>
      <div className="space-y-5">
        <BreadcrumbNav
          items={
            job?.source_kind === "single"
              ? [
                  { label: "Jobs", href: jobsHome(datasetKey) },
                  { label: taskId, href: null },
                  { label: runId, href: null },
                ]
              : [
                  { label: "Jobs", href: jobsHome(datasetKey) },
                  { label: jobId, href: jobPath(datasetKey, jobId) },
                  {
                    label: taskId,
                    href: siblingRunIds.length > 1 ? taskPath(datasetKey, jobId, taskId) : null,
                  },
                  { label: runId, href: null },
                ]
          }
        />

        <TrialHeader
          runId={runId}
          taskId={taskId}
          trial={trial}
          prevId={prevId}
          nextId={nextId}
          onSibling={goSibling}
          documentTitle
          slotCurrentRunId={slotCurrentRunId}
          slotCurrentStartedAt={slotCurrentStartedAt}
          slotPrevious={slotPrevious}
          onSlotSelect={goSibling}
          actions={<SnapshotShareControl jobId={jobId} runId={runId} />}
        />

        {runCommand ? <CommandStrip command={runCommand} /> : null}

        {loading && <LoadingState label="Loading trial" />}
        {error && <p className="text-sm text-error">{error}</p>}

        {!loading && !error && trial && (
          <>
            <OutcomeStrip trial={trial} />

            <ReplayPanel
              replay={trial.replay}
              trialStatus={trial.status}
              trialScore={trial.score}
            />

            <PhaseTimingBar
              phaseTiming={trial.phase_timing}
              tokenTiming={trial.token_timing}
            />

            {trial.actors && trial.actors.length > 0 ? (
              <ActorsTable actors={trial.actors} fork={trial.fork} replay={trial.replay} />
            ) : null}

            <EvidenceTabs
              availableTabs={availableTabs}
              activeTab={activeTab}
              onTabChange={setActiveTab}
              analysisPanel={
                trial.analysis && trial.analysis.length > 0 ? (
                  <AnalysisPanel reports={trial.analysis} />
                ) : null
              }
              trajLoading={trajLoading}
              steps={steps}
              trajNote={trajNote}
              observationSteps={observationSteps}
              obsLoading={obsLoading}
              obsNote={obsNote}
              taskId={taskId}
              loadScript={loadScript}
              result={result}
              actors={trial.actors || []}
              tree={tree}
              treeLoading={treeLoading}
              selectedPath={selectedPath}
              onSelectPath={setSelectedPath}
              fileContent={fileContent}
              fileLoading={fileLoading}
              fileNote={fileNote}
              treeGroups={treeGroups}
              emptyNote="No evidence files found for this run under the Dataset root."
              fork={trial.fork}
            />

            <p className="text-xs text-mute">
              {job?.source_kind === "single" ? (
                <Link to={jobsHome(datasetKey)} className={INTERNAL_LINK_CLASS}>
                  ← Back to jobs
                </Link>
              ) : siblingRunIds.length > 1 ? (
                <Link
                  to={taskPath(datasetKey, jobId, taskId)}
                  className={INTERNAL_LINK_CLASS}
                >
                  ← Back to trials
                </Link>
              ) : (
                <Link to={jobPath(datasetKey, jobId)} className={INTERNAL_LINK_CLASS}>
                  ← Back to job
                </Link>
              )}
            </p>
          </>
        )}
      </div>
    </Shell>
  );
}
