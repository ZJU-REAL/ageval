import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { FoldVertical, UnfoldVertical } from "lucide-react";

import { HoverTip } from "@ageval/shared/components/hover-tip";
import {
  ForkCut,
  ForkMark,
  type ForkMarkData,
} from "@ageval/shared/components/trial/fork-mark";
import { Button } from "@ageval/shared/components/ui/button";
import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";
import { cn } from "@ageval/shared/lib/utils";

import { TrajectoryOutline } from "./trajectory-outline";
import { StepItem } from "./trajectory/step-item";
import {
  classifyStep,
  isBatchAutoApprovePermission,
  type TrajectoryKind,
} from "./trajectory/step-utils";
import { useTrajectoryOutline } from "./trajectory/use-trajectory-outline";
import { actorLabel, type ActorRow } from "./types";

export { TrajectoryKindFilter } from "./trajectory/kind-filter";
export type { TrajectoryKind } from "./trajectory/step-utils";

const TRAJ_PORT_CLASS =
  "h-[70vh] overflow-y-auto pr-1 [overflow-anchor:none]";

function TrajectorySkeleton() {
  return (
    <div className="space-y-2" aria-hidden>
      {[0, 1, 2].map((i) => (
        <div key={i} className="blob-panel overflow-clip">
          <div className="border-b border-dashed border-hairline bg-thead px-3 pt-3 pb-1.5">
            <div className="h-3 w-24 rounded-[4px] bg-canvas-soft-2" />
          </div>
          <div className="space-y-2 px-4 py-2">
            <div className="h-3 w-[88%] rounded-[4px] bg-canvas-soft" />
            <div className="h-3 w-[64%] rounded-[4px] bg-canvas-soft" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function TrajectoryPanel({
  loading,
  steps,
  note,
  result,
  actors,
  panelRef,
  kind = "all",
  fork,
}: {
  loading: boolean;
  steps: TrajectoryStep[];
  note: string | null;
  result: Record<string, unknown> | null;
  actors: ActorRow[];
  panelRef?: RefObject<HTMLDivElement | null>;
  kind?: TrajectoryKind;
  fork?: ForkMarkData | null;
}) {
  const visibleSteps = useMemo(
    () => steps.filter((s) => !isBatchAutoApprovePermission(s)),
    [steps],
  );
  const shownSteps = useMemo(() => {
    if (kind === "all") return visibleSteps;
    return visibleSteps.filter((s) => classifyStep(s).major === kind);
  }, [kind, visibleSteps]);
  const actorByPid = useMemo(
    () => new Map(actors.map((a) => [a.profile_id || `${a.role}-${a.agent}`, a])),
    [actors],
  );
  const multiRole = useMemo(() => {
    const ids = new Set<string>();
    for (const s of shownSteps) {
      if (typeof s.profile_id === "string" && s.profile_id) ids.add(s.profile_id);
    }
    if (ids.size >= 2) return true;
    const actorIds = new Set(
      actors
        .map((a) => a.profile_id)
        .filter((p): p is string => typeof p === "string" && !!p),
    );
    return actorIds.size >= 2;
  }, [shownSteps, actors]);
  const invokes = useMemo(() => {
    type Block = {
      turn: number | null;
      profileId: string | null;
      steps: TrajectoryStep[];
    };
    const blocks: Block[] = [];
    for (const s of shownSteps) {
      const turn = typeof s.turn_index === "number" ? s.turn_index : null;
      const pid =
        typeof s.profile_id === "string" && s.profile_id ? s.profile_id : null;
      const last = blocks[blocks.length - 1];
      if (last && last.turn != null && last.turn === turn) {
        last.steps.push(s);
        if (!last.profileId && pid) last.profileId = pid;
        continue;
      }
      blocks.push({ turn, profileId: pid, steps: [s] });
    }
    return blocks;
  }, [shownSteps]);
  const showInvokeHeaders = multiRole && invokes.length >= 2;
  const [allExpanded, setAllExpanded] = useState(true);
  const [expandGen, setExpandGen] = useState(0);
  const invokeHeaderRef = useRef<HTMLHeadingElement>(null);
  const trajScrollRef = useRef<HTMLDivElement>(null);

  const {
    outlineHostRef,
    outlineItems,
    activeStepId,
    outlineDocked,
    jumpToStep,
  } = useTrajectoryOutline(shownSteps, trajScrollRef);

  useLayoutEffect(() => {
    const header = invokeHeaderRef.current;
    const container = trajScrollRef.current;
    if (!showInvokeHeaders || !header || !container) return;
    const apply = () =>
      container.style.setProperty("--traj-invoke-h", `${header.offsetHeight}px`);
    const ro = new ResizeObserver(apply);
    ro.observe(header);
    apply();
    return () => {
      ro.disconnect();
      container.style.removeProperty("--traj-invoke-h");
    };
  }, [showInvokeHeaders, invokes]);

  useEffect(() => {
    const el = trajScrollRef.current;
    if (!el) return;
    el.scrollTop = 0;
  }, [kind]);

  function withOutline(body: ReactNode) {
    if (outlineItems.length < 2) return body;
    return (
      <div ref={outlineHostRef} className="relative lg:pr-10 xl:pr-0">
        {body}
        <div className="pointer-events-none absolute inset-y-0 right-0 z-30 hidden w-10 lg:block xl:left-full xl:right-auto xl:w-[12.5%] xl:pl-3">
          <div
            inert={outlineDocked ? undefined : true}
            aria-hidden={outlineDocked ? undefined : true}
            className={cn(
              "sticky top-3 z-10 flex justify-end overflow-visible",
              "motion-safe:transition-opacity motion-safe:duration-200 motion-safe:ease-smooth",
              outlineDocked
                ? "pointer-events-auto opacity-100"
                : "pointer-events-none opacity-0",
            )}
          >
            <TrajectoryOutline
              items={outlineItems}
              activeId={activeStepId}
              onJump={jumpToStep}
            />
          </div>
        </div>
      </div>
    );
  }

  const scroller = (children: ReactNode) => (
    <div
      ref={(el) => {
        trajScrollRef.current = el;
        if (panelRef) panelRef.current = el;
      }}
      className={cn(TRAJ_PORT_CLASS, showInvokeHeaders && "space-y-4")}
    >
      {children}
    </div>
  );

  if (loading && !visibleSteps.length) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-3">
          <p className="text-xs text-mute">
            Trajectory is observational only; independent evaluator owns PASS.
          </p>
          <span className="h-3.5 w-3.5 shrink-0" aria-hidden />
        </div>
        {scroller(
          <div role="status" aria-live="polite" aria-busy="true">
            <span className="sr-only">Loading trajectory</span>
            <TrajectorySkeleton />
          </div>,
        )}
      </div>
    );
  }

  if (!visibleSteps.length) {
    return (
      <div className="space-y-2">
        <ForkCut fork={fork} />
        <p className="text-sm text-mute">No trajectory.jsonl steps for this run.</p>
        {result ? (
          <pre className="text-xs font-mono bg-canvas-soft rounded-[10px] p-3 overflow-auto max-h-64">
            {JSON.stringify(result, null, 2)}
          </pre>
        ) : null}
      </div>
    );
  }

  function renderSteps(
    list: TrajectoryStep[],
    hideTurnIndex = false,
    start = 0,
  ) {
    let cutAt = -1;
    if (fork?.parent_attempt_id && kind === "all") {
      for (let i = list.length - 1; i >= 0; i -= 1) {
        if (list[i]?.inherited === true) {
          cutAt = i;
          break;
        }
      }
    }
    const before = cutAt >= 0 ? list.slice(0, cutAt + 1) : list;
    const after = cutAt >= 0 ? list.slice(cutAt + 1) : [];
    const showCut = Boolean(fork?.parent_attempt_id) && kind === "all";
    return (
      <div className="space-y-2">
        {showCut && cutAt < 0 ? <ForkCut fork={fork} /> : null}
        {before.length ? (
          <ol className="space-y-2">
            {before.map((s, i) => (
              <StepItem
                key={`${s.invocation || ""}-${s.line || i}-${start + i}`}
                s={s}
                stepId={`traj-step-${start + i}`}
                hideTurnIndex={hideTurnIndex}
                allExpanded={allExpanded}
                expandGen={expandGen}
              />
            ))}
          </ol>
        ) : null}
        {showCut && cutAt >= 0 ? <ForkCut fork={fork} /> : null}
        {after.length ? (
          <ol className="space-y-2">
            {after.map((s, i) => (
              <StepItem
                key={`${s.invocation || ""}-${s.line || i}-${start + cutAt + 1 + i}`}
                s={s}
                stepId={`traj-step-${start + cutAt + 1 + i}`}
                hideTurnIndex={hideTurnIndex}
                allExpanded={allExpanded}
                expandGen={expandGen}
              />
            ))}
          </ol>
        ) : null}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {note ? <p className="text-xs text-mute">{note}</p> : null}
      <div className="flex items-center justify-between gap-3">
        <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-mute">
          <span>
            Trajectory is observational only; independent evaluator owns PASS.
          </span>
          <ForkMark fork={fork} />
        </p>
        <HoverTip content={allExpanded ? "Collapse all" : "Expand all"}>
          <Button
            type="button"
            variant="ghost"
            size="iconSm"
            onClick={() => {
              setAllExpanded((v) => !v);
              setExpandGen((n) => n + 1);
            }}
            aria-label={allExpanded ? "Collapse all" : "Expand all"}
            className="shrink-0"
          >
            {allExpanded ? (
              <FoldVertical className="h-3.5 w-3.5" aria-hidden />
            ) : (
              <UnfoldVertical className="h-3.5 w-3.5" aria-hidden />
            )}
          </Button>
        </HoverTip>
      </div>
      {shownSteps.length === 0 ? (
        <p className="text-sm text-mute">No steps in this view.</p>
      ) : showInvokeHeaders ? (
        withOutline(
          scroller(
            (() => {
              let cursor = 0;
              return invokes.map((block, i) => {
                const start = cursor;
                cursor += block.steps.length;
                const actor = block.profileId
                  ? actorByPid.get(block.profileId)
                  : undefined;
                const who = block.profileId
                  ? actorLabel(actor, block.profileId)
                  : null;
                const title =
                  block.turn != null
                    ? who
                      ? `invoke ${block.turn} · ${who}`
                      : `invoke ${block.turn}`
                    : who || "invoke";
                return (
                  <section
                    key={`${block.turn ?? "x"}-${i}`}
                    className="space-y-2"
                  >
                    <h3
                      ref={i === 0 ? invokeHeaderRef : undefined}
                      className="relative sticky top-0 z-20 bg-canvas py-1 text-xs font-medium text-ink"
                    >
                      {title}
                      <span className="text-mute font-normal ml-2">
                        {block.steps.length} step
                        {block.steps.length === 1 ? "" : "s"}
                      </span>
                    </h3>
                    {renderSteps(block.steps, true, start)}
                  </section>
                );
              });
            })(),
          ),
        )
      ) : (
        withOutline(scroller(renderSteps(shownSteps)))
      )}
    </div>
  );
}
