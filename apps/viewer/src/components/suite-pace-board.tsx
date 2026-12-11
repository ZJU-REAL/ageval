import { Info } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { Button } from "@ageval/shared/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@ageval/shared/components/ui/tooltip";
import { cn, formatDate } from "@ageval/shared/lib/utils";

import {
  formatDurationMs,
  formatTimeLeft,
  suitePace,
  timeLeftNote,
  type PaceTask,
  type SuitePace,
} from "@/lib/suite-pace";
import {
  axisLabel,
  clampScale,
  placePaceMarks,
  PLOT_SVG_HEIGHT,
  smoothPath,
  TONE_DOT,
  toneLabel,
  yOf,
  type Placed,
} from "@/lib/suite-pace-layout";

function TimeLeftInfo({ pace }: { pace: SuitePace }) {
  return (
    <TooltipProvider delayDuration={80}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="iconSm"
            aria-label="How time left is estimated"
          >
            <Info className="h-3.5 w-3.5" aria-hidden />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="left" className="max-w-xs px-3 py-2 text-sm leading-5">
          {timeLeftNote(pace)}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

function DurationScroll({
  pace,
  onOpenTask,
}: {
  pace: SuitePace;
  onOpenTask: (taskId: string) => void;
}) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const stickToEnd = useRef(true);
  const desiredScale = useRef(1);
  const [gapScale, setGapScale] = useState(1);
  const pendingZoom = useRef<{ unit: number; viewX: number } | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ dist: number } | null>(null);
  const suppressClick = useRef(false);
  const { marks, width, axis } = useMemo(
    () => placePaceMarks(pace, gapScale),
    [pace, gapScale],
  );
  const history = marks.filter((mark) => mark.tone !== "forecast");
  const forecast = marks.filter((mark) => mark.tone === "forecast");
  const historyPath = smoothPath(history);
  const forecastPath = smoothPath(
    forecast.length && history.length
      ? [history[history.length - 1] as Placed, ...forecast]
      : [],
  );

  const applyZoom = (clientX: number, factor: number) => {
    const el = scrollerRef.current;
    if (!el || !Number.isFinite(factor) || factor <= 0) return;
    const next = clampScale(desiredScale.current * factor);
    if (next === desiredScale.current) return;
    const rect = el.getBoundingClientRect();
    const viewX = clientX - rect.left;
    pendingZoom.current = { unit: (el.scrollLeft + viewX) / gapScale, viewX };
    desiredScale.current = next;
    setGapScale(next);
  };
  const applyZoomRef = useRef(applyZoom);
  applyZoomRef.current = applyZoom;

  useLayoutEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const pending = pendingZoom.current;
    if (pending) {
      el.scrollLeft = pending.unit * gapScale - pending.viewX;
      pendingZoom.current = null;
      stickToEnd.current = el.scrollLeft + el.clientWidth >= el.scrollWidth - 8;
      return;
    }
    if (stickToEnd.current) el.scrollLeft = el.scrollWidth;
  }, [width, gapScale]);

  useEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      const factor = Math.exp(-event.deltaY * 0.01);
      applyZoomRef.current(event.clientX, factor);
    };
    const gestureOrigin = { scale: 1 };
    const onGestureStart = (event: Event) => {
      event.preventDefault();
      gestureOrigin.scale = desiredScale.current;
    };
    const onGestureChange = (event: Event) => {
      event.preventDefault();
      const gesture = event as Event & { scale?: number; clientX?: number };
      if (typeof gesture.scale !== "number" || gesture.scale <= 0) return;
      const next = clampScale(gestureOrigin.scale * gesture.scale);
      const from = desiredScale.current;
      if (next === from) return;
      const clientX =
        typeof gesture.clientX === "number"
          ? gesture.clientX
          : el.getBoundingClientRect().left + el.clientWidth / 2;
      applyZoomRef.current(clientX, next / from);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("gesturestart", onGestureStart);
    el.addEventListener("gesturechange", onGestureChange);
    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("gesturestart", onGestureStart);
      el.removeEventListener("gesturechange", onGestureChange);
    };
  }, []);

  return (
    <div className="mt-3 flex items-end">
      <div className="relative h-[132px] w-14 shrink-0">
        {axis.ticks.map((tick) => (
          <span
            key={tick}
            className="absolute right-2 -translate-y-1/2 font-mono text-xs text-mute tabular-nums"
            style={{ top: yOf(tick, axis.top) }}
          >
            {axisLabel(tick, axis.step)}
          </span>
        ))}
      </div>
      <div
        ref={scrollerRef}
        className="min-w-0 flex-1 touch-pan-x overflow-x-auto border-b border-hairline"
        aria-label="Task durations. Pinch to change the spacing."
        onPointerDown={(event) => {
          const el = event.currentTarget;
          pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
          if (pointers.current.size < 2) return;
          for (const id of pointers.current.keys()) el.setPointerCapture(id);
          const pair = [...pointers.current.values()];
          const a = pair[0];
          const b = pair[1];
          if (!a || !b) return;
          pinch.current = { dist: Math.hypot(a.x - b.x, a.y - b.y) };
        }}
        onPointerMove={(event) => {
          if (!pointers.current.has(event.pointerId)) return;
          pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
          if (pointers.current.size < 2 || !pinch.current) return;
          const pair = [...pointers.current.values()];
          const a = pair[0];
          const b = pair[1];
          if (!a || !b) return;
          const dist = Math.hypot(a.x - b.x, a.y - b.y);
          if (pinch.current.dist < 8 || dist < 8) {
            pinch.current = { dist };
            return;
          }
          const factor = dist / pinch.current.dist;
          pinch.current = { dist };
          suppressClick.current = true;
          applyZoom((a.x + b.x) / 2, factor);
        }}
        onPointerUp={(event) => {
          pointers.current.delete(event.pointerId);
          if (pointers.current.size < 2) pinch.current = null;
        }}
        onPointerCancel={(event) => {
          pointers.current.delete(event.pointerId);
          pinch.current = null;
        }}
        onScroll={(event) => {
          const el = event.currentTarget;
          stickToEnd.current = el.scrollLeft + el.clientWidth >= el.scrollWidth - 8;
        }}
      >
        <div className="relative" style={{ width, height: PLOT_SVG_HEIGHT }}>
          <svg
            width={width}
            height={PLOT_SVG_HEIGHT}
            viewBox={`0 0 ${width} ${PLOT_SVG_HEIGHT}`}
            className="pointer-events-none block"
            role="img"
            aria-label="Task durations. Pinch to change the spacing. Newest at the right."
          >
            {axis.ticks.map((tick) => (
              <line
                key={tick}
                x1={0}
                x2={width}
                y1={yOf(tick, axis.top)}
                y2={yOf(tick, axis.top)}
                className="stroke-hairline"
                strokeWidth={1}
              />
            ))}
            {historyPath ? (
              <path
                d={historyPath}
                fill="none"
                className="stroke-body"
                strokeWidth={1.5}
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ) : null}
            {forecastPath ? (
              <path
                d={forecastPath}
                fill="none"
                className="stroke-link"
                strokeWidth={1.5}
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeDasharray="4 4"
              />
            ) : null}
          </svg>
          <TooltipProvider delayDuration={200}>
            {marks.map((mark) => {
              const openable = mark.tone !== "forecast";
              return (
                <Tooltip key={`${mark.tone}-${mark.taskId}`}>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      className={cn(
                        "absolute z-10 flex size-5 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70",
                        openable ? "cursor-pointer" : "cursor-default",
                      )}
                      style={{ left: mark.x, top: mark.y }}
                      aria-label={
                        openable
                          ? `${mark.taskId}, ${formatDurationMs(mark.durationMs)}, ${toneLabel(mark.tone)}`
                          : `${mark.taskId}, not started`
                      }
                      onClick={() => {
                        if (suppressClick.current) {
                          suppressClick.current = false;
                          return;
                        }
                        if (openable) onOpenTask(mark.taskId);
                      }}
                    >
                      <span className={cn("size-2 rounded-full", TONE_DOT[mark.tone])} />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="top" className="max-w-xs px-3 py-2 text-sm leading-5">
                    <span className="block font-medium text-ink">{mark.taskId}</span>
                    <span className="block text-body">{toneLabel(mark.tone)}</span>
                    <span className="block font-mono tabular-nums text-ink">
                      {mark.tone === "forecast"
                        ? `about ${formatDurationMs(mark.durationMs)}`
                        : formatDurationMs(mark.durationMs)}
                    </span>
                    {mark.finishedAt != null ? (
                      <span className="block text-mute">{formatDate(mark.finishedAt)}</span>
                    ) : null}
                  </TooltipContent>
                </Tooltip>
              );
            })}
          </TooltipProvider>
        </div>
      </div>
    </div>
  );
}

/** Finished/total and time left, above a suite's task table. */
export function SuitePaceBoard({
  tasks,
  onOpenTask,
}: {
  tasks: PaceTask[];
  onOpenTask: (taskId: string) => void;
}) {
  const pace = useMemo(() => suitePace(tasks), [tasks]);
  const showChart = pace.dots.length > 0 || pace.forecast.length > 0;

  return (
    <section className="blob-panel p-4" aria-label="Suite progress">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-body">Tasks</p>
          <p className="figure font-mono tabular-nums text-ink">
            {pace.done}/{pace.total}
          </p>
        </div>
        <div className="text-right">
          <div className="flex items-center justify-end">
            <p className="text-sm text-body">Time left</p>
            <TimeLeftInfo pace={pace} />
          </div>
          <p className="figure font-mono tabular-nums text-ink">{formatTimeLeft(pace)}</p>
        </div>
      </div>
      {showChart ? <DurationScroll pace={pace} onOpenTask={onOpenTask} /> : null}
    </section>
  );
}
