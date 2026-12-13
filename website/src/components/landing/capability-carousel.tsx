"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowRight } from "lucide-react";
import type { CarouselEntry, FeatureId } from "./copy";
import { FEATURE_META, SketchIllustration } from "./sketches";

type CapabilityCarouselProps = {
  entries: readonly CarouselEntry[];
  ariaLabel: string;
  prevLabel: string;
  nextLabel: string;
  detailsLabel: string;
};

const SPREAD = [0, 1, 1.84, 2.54, 3.12, 3.6] as const;
const SCALES = [1.04, 0.81, 0.63, 0.48, 0.38, 0.32] as const;

export function CapabilityCarousel({
  entries,
  ariaLabel,
  prevLabel,
  nextLabel,
  detailsLabel,
}: CapabilityCarouselProps) {
  const [active, setActive] = useState(0);
  const deskRef = useRef<HTMLDivElement>(null);
  const folioRef = useRef<HTMLElement>(null);
  const plateRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const prevPlacesRef = useRef<number[] | null>(null);
  const holdRef = useRef(false);
  const untilRef = useRef(0);
  const swipeOriginRef = useRef<number | null>(null);
  const swipedRef = useRef(false);
  const clearHighlightRef = useRef<() => void>(() => {});

  const n = entries.length;

  const show = useCallback(
    (index: number, manual = true) => {
      const next = ((index % n) + n) % n;
      if (manual) untilRef.current = Date.now() + 5500;
      setActive(next);
    },
    [n],
  );

  // Position and scale plates; suppress transitions ONLY for the single layout frame on initial mount or edge wrap.
  useLayoutEffect(() => {
    const desk = deskRef.current;
    if (!desk) return;
    const prevPlaces = prevPlacesRef.current;
    const nextPlaces: number[] = [];
    const jumped: HTMLButtonElement[] = [];

    for (let i = 0; i < n; i++) {
      const el = plateRefs.current[i];
      const place = ((i - active + n + n / 2) % n) - n / 2;
      nextPlaces.push(place);
      if (!el) continue;

      const dist = Math.abs(place);
      const isJump = !prevPlaces || Math.abs(place - prevPlaces[i]) > 2;
      if (isJump) {
        el.classList.add("fn-jump");
        jumped.push(el);
      }

      const pos = Math.sign(place) * SPREAD[Math.min(dist, SPREAD.length - 1)];
      const scale = SCALES[Math.min(dist, SCALES.length - 1)];
      el.style.setProperty("--place", String(place));
      el.style.setProperty("--pos", String(pos));
      el.style.setProperty("--scale", String(scale));
    }

    prevPlacesRef.current = nextPlaces;

    if (jumped.length > 0) {
      // Force synchronous reflow so new transforms commit without transition, then re-enable hover/slide transitions immediately.
      void desk.offsetWidth;
      for (const el of jumped) el.classList.remove("fn-jump");
    }
  }, [active, n]);

  // Auto-rotation (paused on hover, focus, hidden tab, or reduced motion)
  useEffect(() => {
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const timer = window.setInterval(() => {
      if (
        !reducedMotion.matches &&
        !document.hidden &&
        !holdRef.current &&
        !(folioRef.current && folioRef.current.contains(document.activeElement)) &&
        Date.now() > untilRef.current
      ) {
        show(active + 1, false);
      }
    }, 3600);
    return () => window.clearInterval(timer);
  }, [active, show]);

  useEffect(() => {
    return () => clearHighlightRef.current();
  }, []);

  function goToCard(id: FeatureId) {
    clearHighlightRef.current();
    const target = document.getElementById(id);
    if (!target) return;

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let timer = 0;

    function clear() {
      window.removeEventListener("scroll", settle);
      window.clearTimeout(timer);
      target?.classList.remove("is-reached");
    }

    function settle() {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        window.removeEventListener("scroll", settle);
        target?.classList.add("is-reached");
        timer = window.setTimeout(clear, 1650);
      }, 90);
    }

    clearHighlightRef.current = clear;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center", behavior: reducedMotion ? "instant" : "smooth" });
    window.addEventListener("scroll", settle, { passive: true });
    settle();
  }

  const current = entries[active];

  return (
    <section
      ref={folioRef}
      className="fn-folio"
      aria-label={ariaLabel}
      onPointerEnter={(e) => {
        if (e.pointerType === "mouse") holdRef.current = true;
      }}
      onPointerLeave={() => {
        holdRef.current = false;
      }}
      onKeyDown={(e) => {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
          e.preventDefault();
          const next = ((active + (e.key === "ArrowRight" ? 1 : -1)) % n + n) % n;
          show(next, true);
          plateRefs.current[next]?.focus({ preventScroll: true });
        }
      }}
    >
      <div
        ref={deskRef}
        className="fn-desk"
        onPointerDown={(e) => {
          swipeOriginRef.current = e.clientX;
          swipedRef.current = false;
        }}
        onPointerCancel={() => {
          swipeOriginRef.current = null;
        }}
        onPointerUp={(e) => {
          if (swipeOriginRef.current !== null && Math.abs(e.clientX - swipeOriginRef.current) > 35) {
            show(active + (swipeOriginRef.current > e.clientX ? 1 : -1), true);
            swipedRef.current = true;
          }
          swipeOriginRef.current = null;
        }}
        onClickCapture={(e) => {
          if (swipedRef.current && e.detail > 0) {
            e.stopPropagation();
          }
          swipedRef.current = false;
        }}
      >
        {entries.map((entry, i) => {
          const isPressed = i === active;
          return (
            <button
              key={entry.id}
              type="button"
              ref={(el) => {
                plateRefs.current[i] = el;
              }}
              className="fn-plate"
              aria-label={entry.name}
              aria-controls="fn-plate-caption"
              aria-pressed={isPressed}
              tabIndex={isPressed ? 0 : -1}
              onClick={() => show(i, true)}
            >
              <SketchIllustration index={FEATURE_META[entry.id].sketchIndex} />
            </button>
          );
        })}
      </div>

      <div className="fn-legend">
        <button
          type="button"
          className="fn-legend-arrow fn-legend-prev"
          aria-label={prevLabel}
          onClick={() => show(active - 1, true)}
        >
          <ArrowRight aria-hidden="true" />
        </button>

        <div className="fn-callout" id="fn-plate-caption" aria-live="polite">
          <div key={current.id} className="fn-callout-body">
            <h2>
              <span>{current.name}</span>
              <button
                type="button"
                className="fn-jump-link"
                aria-controls={current.id}
                onClick={() => goToCard(current.id)}
              >
                {detailsLabel}
                <ArrowRight aria-hidden="true" />
              </button>
            </h2>
            <p>{current.desc}</p>
          </div>
        </div>

        <button
          type="button"
          className="fn-legend-arrow"
          aria-label={nextLabel}
          onClick={() => show(active + 1, true)}
        >
          <ArrowRight aria-hidden="true" />
        </button>
      </div>
    </section>
  );
}
