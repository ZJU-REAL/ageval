import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent,
} from "react";
import { Check, ChevronDown, Copy } from "lucide-react";

import { HoverTip } from "@ageval/shared/components/hover-tip";
import { MarkdownBody } from "@ageval/shared/components/markdown";
import { Button } from "@ageval/shared/components/ui/button";
import { CodeHighlight } from "@ageval/shared/lib/code-highlight";
import { findScrollParent } from "@ageval/shared/lib/scroll-port";
import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";
import { cn } from "@ageval/shared/lib/utils";

import {
  STEP_TONE,
  classifyStep,
  formatElapsedMs,
  resolveStepBody,
  stepElapsedMs,
  stepIcon,
  type BodyKind,
} from "./step-utils";

/* Folded steps preview ~this many lines; the next half-line fades as a hint. */
const PREVIEW_LINES = 2.5;

/* Folded preview: height + a fade-out over the final half-line. */
const PREVIEW_FOLD: Record<BodyKind, string> = {
  json: "max-h-[50px] [mask-image:linear-gradient(to_bottom,black_40px,transparent_50px)]",
  markdown:
    "max-h-[60px] [mask-image:linear-gradient(to_bottom,black_48px,transparent_60px)]",
  text: "max-h-[50px] [mask-image:linear-gradient(to_bottom,black_40px,transparent_50px)]",
};

function overflowsPreview(el: HTMLElement): boolean {
  const probe =
    el.firstElementChild instanceof HTMLElement ? el.firstElementChild : el;
  const lh = parseFloat(getComputedStyle(probe).lineHeight);
  const line = Number.isFinite(lh) && lh > 0 ? lh : 20;
  return el.scrollHeight > PREVIEW_LINES * line + 1;
}

function CopyBodyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  async function onCopy(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      /* ignore */
    }
  }
  return (
    <HoverTip content={copied ? "Copied" : "Copy"}>
      <Button
        type="button"
        variant="ghost"
        size="iconSm"
        onClick={onCopy}
        aria-label={copied ? "Copied" : "Copy step"}
        className="shrink-0"
      >
        {copied ? (
          <Check className="h-3.5 w-3.5" aria-hidden />
        ) : (
          <Copy className="h-3.5 w-3.5" aria-hidden />
        )}
      </Button>
    </HoverTip>
  );
}

function stepBodyContent(body: string, kind: BodyKind) {
  if (kind === "json") {
    return (
      <pre className="m-0 overflow-x-auto font-mono text-[12px] leading-5">
        <CodeHighlight content={body} />
      </pre>
    );
  }
  if (kind === "markdown") {
    return <MarkdownBody source={body} />;
  }
  return (
    <pre className="m-0 whitespace-pre-wrap break-words font-mono text-[13px] leading-5 text-body">
      {body}
    </pre>
  );
}

export function StepItem({
  s,
  stepId,
  hideTurnIndex,
  allExpanded,
  expandGen,
}: {
  s: TrajectoryStep;
  stepId: string;
  hideTurnIndex: boolean;
  allExpanded: boolean;
  expandGen: number;
}) {
  const liRef = useRef<HTMLLIElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const repositionRef = useRef(false);
  const [overflows, setOverflows] = useState(false);
  const [open, setOpen] = useState(true);

  const flags = classifyStep(s);
  const {
    major,
    label,
    isToolCall,
    isObservation,
    isTerminal,
    isPermission,
  } = flags;
  const Icon = stepIcon({
    ...flags,
    kind: s.kind,
    functionName: s.function_name,
  });
  const { body, bodyKind } = resolveStepBody(s, flags);

  const statusRaw = typeof s.status === "string" ? s.status.trim() : "";
  const statusLower = statusRaw.toLowerCase();
  const showStatus =
    Boolean(statusRaw) &&
    !["completed", "complete", "success", "ok", "done"].includes(statusLower);
  const elapsed = stepElapsedMs(s);

  useLayoutEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    const check = () => setOverflows(overflowsPreview(el));
    check();
    const ro = new ResizeObserver(check);
    ro.observe(el);
    return () => ro.disconnect();
  }, [body, bodyKind, overflows]);

  useEffect(() => {
    if (!overflows || expandGen === 0) return;
    setOpen(allExpanded);
  }, [overflows, allExpanded, expandGen]);

  function toggleOpen() {
    const li = liRef.current;
    if (li) {
      const scroller = findScrollParent(li);
      const offset =
        parseFloat(
          getComputedStyle(scroller).getPropertyValue("--traj-invoke-h"),
        ) || 0;
      const delta =
        li.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
      if (delta < offset - 1) repositionRef.current = true;
    }
    setOpen((v) => !v);
  }

  useLayoutEffect(() => {
    if (!repositionRef.current) return;
    repositionRef.current = false;
    const li = liRef.current;
    if (!li) return;
    const scroller = findScrollParent(li);
    const offset =
      parseFloat(
        getComputedStyle(scroller).getPropertyValue("--traj-invoke-h"),
      ) || 0;
    const target =
      li.getBoundingClientRect().top -
      scroller.getBoundingClientRect().top +
      scroller.scrollTop -
      offset;
    scroller.scrollTop = Math.max(0, target);
  }, [open]);

  const collapsed = overflows && !open;

  return (
    <li
      ref={liRef}
      data-traj-step={stepId}
      className={cn(
        "blob-panel overflow-clip",
        isObservation && "bg-canvas-soft/40",
      )}
    >
      <div className="sticky top-[var(--traj-invoke-h,0px)] z-10 rounded-t-[6px] border-b border-dashed border-hairline bg-thead px-3 pt-2.5 pb-2 text-xs">
        <div className="flex items-center gap-3">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <span className="inline-flex items-center gap-1.5 font-semibold uppercase tracking-wide text-ink">
              <Icon
                className={cn("h-3.5 w-3.5 shrink-0", STEP_TONE[major])}
                aria-hidden
              />
              {label}
            </span>
            {!hideTurnIndex && s.turn_index != null ? (
              <span className="text-mute font-normal normal-case tracking-normal">
                turn {s.turn_index}
              </span>
            ) : null}
            {s.kind && isToolCall && s.kind !== label ? (
              <span className="rounded-[4px] bg-canvas-soft border border-hairline px-1.5 py-0 font-mono text-[11px] text-mute font-normal normal-case tracking-normal">
                {s.kind}
              </span>
            ) : null}
          </div>
          <div className="ml-auto flex flex-col items-end gap-0.5 min-w-0 max-w-[min(100%,36rem)] text-right text-mute font-normal normal-case tracking-normal">
            {showStatus ? (
              <span
                className={cn(
                  statusLower.includes("fail") ||
                    statusLower.includes("error") ||
                    statusLower.includes("cancel")
                    ? "text-error"
                    : undefined,
                )}
              >
                {statusRaw}
              </span>
            ) : null}
            {s.stop_reason ? <span>{s.stop_reason}</span> : null}
            {s.ok === false ? <span className="text-error">not ok</span> : null}
            {elapsed != null ? <span>{formatElapsedMs(elapsed)}</span> : null}
          </div>
          {body && overflows ? (
            <HoverTip content={open ? "Collapse" : "Expand"}>
              <Button
                type="button"
                variant="ghost"
                size="iconSm"
                onClick={toggleOpen}
                aria-expanded={open}
                aria-label={open ? "Collapse step" : "Expand step"}
                className="shrink-0"
              >
                <ChevronDown
                  className={cn(
                    "h-3.5 w-3.5",
                    "motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-smooth",
                    open && "rotate-180",
                  )}
                  aria-hidden
                />
              </Button>
            </HoverTip>
          ) : null}
          {body ? <CopyBodyButton text={body} /> : null}
        </div>
      </div>
      {body ? (
        <div className="px-4 py-2">
          <div
            className={cn(
              collapsed && "overflow-hidden",
              collapsed && PREVIEW_FOLD[bodyKind],
            )}
          >
            <div ref={contentRef}>{stepBodyContent(body, bodyKind)}</div>
          </div>
        </div>
      ) : !isTerminal ? (
        s.error ? (
          <p className="px-4 py-2 text-sm text-error">{String(s.error)}</p>
        ) : isPermission ? (
          <p className="px-4 py-2 text-sm text-mute">
            permission (no decision fields)
          </p>
        ) : isToolCall || isObservation ? (
          <p className="px-4 py-2 text-sm text-mute">
            {isToolCall ? "tool call (no args)" : "observation (empty)"}
          </p>
        ) : null
      ) : null}
    </li>
  );
}
