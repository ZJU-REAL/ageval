import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { HoverTip, TruncateTip } from "@ageval/shared/components/hover-tip";
import { ModelLabel } from "@ageval/shared/components/model-label";
import {
  trialsForRef,
  waffleTaskIds,
  type ChartSuite,
  type TrialKind,
  type WaffleTrial,
} from "@ageval/shared/lib/leaderboard-charts";
import { cn, displayLabelsFromOverlay } from "@ageval/shared/lib/utils";

const KIND_CLASS: Record<TrialKind, string> = {
  pass: "bg-link",
  fail: "bg-canvas-soft-2 border border-hairline-strong",
  error: "bg-error",
};

export function EmptyBoard({
  emptyTitle,
  emptyBody,
}: {
  emptyTitle?: string;
  emptyBody?: string;
}) {
  return (
    <div className="blob-panel space-y-3 p-6">
      <p className="text-sm font-medium text-ink">
        {emptyTitle || "No Leaderboard rows yet"}
      </p>
      <p className="text-sm text-mute">
        {emptyBody ||
          "Public board lists complete, release-bound suites after Dataset org listing approval. Incomplete or draft-bound runs stay on Internal and the task Jobs list. Upload with ageval results upload-suite, then request listing. Metrics are observational, not a suite-level PASS."}
      </p>
    </div>
  );
}

export function LeaderboardWaffle({
  suites,
  onOpenSuite,
  onOpenTrial,
  emptyTitle,
  emptyBody,
  showCaption = true,
}: {
  suites: ChartSuite[];
  onOpenSuite?: (suiteRunId: string | null) => void;
  onOpenTrial?: (suite: ChartSuite, trial: WaffleTrial) => void;
  emptyTitle?: string;
  emptyBody?: string;
  showCaption?: boolean;
}) {
  const tasks = waffleTaskIds(suites);
  const ranked = [...suites].sort((a, b) => {
    const av = a.pass_rate ?? -1;
    const bv = b.pass_rate ?? -1;
    if (av !== bv) return bv - av;
    return a.suite_run_id.localeCompare(b.suite_run_id);
  });

  if (suites.length === 0) {
    return <EmptyBoard emptyTitle={emptyTitle} emptyBody={emptyBody} />;
  }

  function openTrial(suite: ChartSuite, trial: WaffleTrial) {
    if (onOpenTrial) {
      onOpenTrial(suite, trial);
      return;
    }
    onOpenSuite?.(suite.suite_run_id);
  }

  const columns = `12rem repeat(${ranked.length}, max-content)`;

  return (
    <div className="space-y-3">
      {showCaption ? (
        <p className="text-xs text-mute">
          Each square is one trial. Click a square with uploaded Attempt evidence
          to open that job. Metrics are observational, not a suite PASS.
        </p>
      ) : null}
      <div className="blob-panel max-h-[min(70vh,40rem)] overflow-auto">
        <div
          className="grid w-max min-w-full"
          style={{ gridTemplateColumns: columns }}
        >
          <div className="sticky top-0 left-0 z-20 border-b border-dashed border-b-hairline-strong border-r border-r-hairline-soft bg-thead" />
          {ranked.map((suite) => {
            const labels = displayLabelsFromOverlay(suite.job_overlay);
            const model = labels.model || suite.model_label || "—";
            const harness = labels.agent || suite.agent_label || "—";
            return (
              <HoverTip
                key={suite.suite_run_id}
                content={
                  <span>
                    <span className="block font-medium">
                      {harness} / {model}
                    </span>
                    <span className="text-mute">Click to open suite run</span>
                  </span>
                }
              >
                <button
                  type="button"
                  className="sticky top-0 z-10 flex min-w-[4.75rem] flex-col items-center justify-end gap-0.5 border-b border-dashed border-b-hairline-strong border-r border-r-hairline-soft bg-thead px-2.5 py-2 text-left text-sm hover:bg-canvas-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70"
                  aria-label={`${harness} ${model}. Click to open suite run`}
                  onClick={() => onOpenSuite?.(suite.suite_run_id)}
                >
                  <ModelLabel
                    value={model}
                    tip={false}
                    clip={false}
                    empty="—"
                  />
                  <HarnessLabel
                    value={harness}
                    tip={false}
                    clip={false}
                    className="text-mute"
                    empty="—"
                  />
                </button>
              </HoverTip>
            );
          })}
          {tasks.map((taskId) => (
            <WaffleTaskRow
              key={taskId}
              taskId={taskId}
              suites={ranked}
              onOpenTrial={openTrial}
            />
          ))}
        </div>
      </div>
      {showCaption ? <WaffleLegend /> : null}
    </div>
  );
}

export function WaffleLegend() {
  return (
    <p className="flex flex-wrap items-center gap-3.5 font-mono text-[11.5px] text-body">
      <span className="inline-flex items-center gap-1.5">
        <i className="inline-block h-2.5 w-2.5 rounded-[2px] bg-link" />
        pass
      </span>
      <span className="inline-flex items-center gap-1.5">
        <i className="inline-block h-2.5 w-2.5 rounded-[2px] border border-hairline-strong bg-canvas-soft-2" />
        fail
      </span>
      <span className="inline-flex items-center gap-1.5">
        <i className="inline-block h-2.5 w-2.5 rounded-[2px] bg-error" />
        error
      </span>
    </p>
  );
}

function WaffleTaskRow({
  taskId,
  suites,
  onOpenTrial,
}: {
  taskId: string;
  suites: ChartSuite[];
  onOpenTrial: (suite: ChartSuite, trial: WaffleTrial) => void;
}) {
  return (
    <>
      <div className="sticky left-0 z-10 flex min-w-0 items-center overflow-hidden border-b border-r border-hairline-soft bg-card px-2.5 py-2 font-mono text-xs leading-5 text-ink">
        <span className="min-w-0 flex-1">
          <TruncateTip className="block w-full" text={taskId} />
        </span>
      </div>
      {suites.map((suite) => {
        const ref = (suite.task_refs || []).find(
          (row) => (row.task_id || "").trim() === taskId,
        );
        const trials = ref ? trialsForRef(suite.suite_run_id, ref) : [];
        return (
          <div
            key={`${suite.suite_run_id}:${taskId}`}
            className="flex items-center justify-center gap-1 border-b border-r border-hairline-soft px-2.5 py-2"
          >
            {trials.length === 0 ? (
              <span className="text-xs text-mute">—</span>
            ) : (
              trials.map((trial) => {
                const labels = displayLabelsFromOverlay(suite.job_overlay);
                const hint = trial.hasAttempt
                  ? "Click to open job"
                  : "Click to open suite run";
                return (
                  <HoverTip
                    key={trial.key}
                    content={
                      <span>
                        <span className="block font-medium">{taskId}</span>
                        <span className="block">
                          {labels.agent || suite.agent_label} /{" "}
                          {labels.model || suite.model_label}
                        </span>
                        <span className="block">
                          trial {trial.attemptIndex + 1} · {trial.kind}
                        </span>
                        <span className="text-mute">{hint}</span>
                      </span>
                    }
                  >
                    <button
                      type="button"
                      className={cn(
                        "h-2.5 w-2.5 shrink-0 rounded-[2px] motion-safe:transition-transform motion-safe:duration-150 motion-safe:hover:scale-125",
                        KIND_CLASS[trial.kind],
                        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70",
                      )}
                      aria-label={`${taskId} trial ${trial.attemptIndex + 1} ${trial.kind}. ${hint}`}
                      onClick={() => onOpenTrial(suite, trial)}
                    />
                  </HoverTip>
                );
              })
            )}
          </div>
        );
      })}
    </>
  );
}
