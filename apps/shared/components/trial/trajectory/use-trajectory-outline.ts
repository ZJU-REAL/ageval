import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";

import {
  OUTLINE_SMOOTH_PX,
  findScrollParent,
} from "@ageval/shared/lib/scroll-port";
import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";

import { STEP_TONE, classifyStep, outlineText, stepIcon } from "./step-utils";

/** Matches the rail's `top-3` once the port can slide under the shell. */
const OUTLINE_DOCK_PX = 12;
/**
 * The port is 70vh, so its top usually cannot reach the shell.
 * Show the rail once that top has crossed into the upper part of the scrollport.
 */
const OUTLINE_REVEAL_AT = 0.4;

function syncOutlineDock(host: HTMLElement, scroller: HTMLElement): boolean {
  const hostBox = host.getBoundingClientRect();
  const view = scroller.getBoundingClientRect();
  const dock = view.top + OUTLINE_DOCK_PX;
  const top = Math.max(hostBox.top, dock);
  const room = Math.max(0, Math.min(hostBox.bottom, view.bottom) - top);
  host.style.setProperty("--traj-outline-max", `${Math.floor(room)}px`);
  const revealLine = view.top + view.height * OUTLINE_REVEAL_AT;
  return hostBox.top <= revealLine && hostBox.bottom > dock + 24 && room >= 24;
}

export function useTrajectoryOutline(
  shownSteps: TrajectoryStep[],
  trajScrollRef: RefObject<HTMLDivElement | null>,
) {
  const outlineHostRef = useRef<HTMLDivElement>(null);
  const [activeStepId, setActiveStepId] = useState<string | null>(null);
  const [outlineDocked, setOutlineDocked] = useState(false);

  const outlineItems = useMemo(
    () =>
      shownSteps.map((s, i) => {
        const flags = classifyStep(s);
        const text = outlineText(s);
        return {
          id: `traj-step-${i}`,
          text,
          icon: stepIcon({
            ...flags,
            kind: s.kind,
            functionName: s.function_name,
          }),
          tone: STEP_TONE[flags.major],
          weight: Math.max(1, text.length),
        };
      }),
    [shownSteps],
  );

  useEffect(() => {
    const root = trajScrollRef.current;
    if (!root || outlineItems.length < 2) return;
    const nodes = [...root.querySelectorAll<HTMLElement>("[data-traj-step]")];
    if (!nodes.length) return;
    const visible = new Map<string, number>();
    const pick = () => {
      if (!visible.size) return;
      const top = [...visible.entries()].sort((a, b) => a[1] - b[1])[0];
      if (top) setActiveStepId(top[0]);
    };
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = entry.target.getAttribute("data-traj-step");
          if (!id) continue;
          if (entry.isIntersecting) visible.set(id, entry.boundingClientRect.top);
          else visible.delete(id);
        }
        pick();
      },
      { root, rootMargin: "0px 0px -70% 0px", threshold: [0, 0.25] },
    );
    for (const node of nodes) io.observe(node);
    setActiveStepId(outlineItems[0]?.id ?? null);
    return () => io.disconnect();
  }, [outlineItems, trajScrollRef]);

  useLayoutEffect(() => {
    const host = outlineHostRef.current;
    if (!host || outlineItems.length < 2) return;
    const scroller = findScrollParent(host);
    const apply = () => {
      const docked = syncOutlineDock(host, scroller);
      setOutlineDocked((prev) => (prev === docked ? prev : docked));
    };
    apply();
    scroller.addEventListener("scroll", apply, { passive: true });
    window.addEventListener("resize", apply);
    const ro = new ResizeObserver(apply);
    ro.observe(host);
    return () => {
      scroller.removeEventListener("scroll", apply);
      window.removeEventListener("resize", apply);
      ro.disconnect();
    };
  }, [outlineItems]);

  function jumpToStep(id: string) {
    const root = trajScrollRef.current;
    const el = root?.querySelector<HTMLElement>(`[data-traj-step="${id}"]`);
    if (!root || !el) return;
    setActiveStepId(id);
    const offset =
      parseFloat(getComputedStyle(root).getPropertyValue("--traj-invoke-h")) ||
      0;
    const top =
      el.getBoundingClientRect().top -
      root.getBoundingClientRect().top +
      root.scrollTop -
      offset;
    const dest = Math.max(0, top);
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const smooth =
      !reduced && Math.abs(dest - root.scrollTop) < OUTLINE_SMOOTH_PX;
    root.scrollTo({ top: dest, behavior: smooth ? "smooth" : "auto" });
  }

  return {
    outlineHostRef,
    outlineItems,
    activeStepId,
    outlineDocked,
    jumpToStep,
  };
}
