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

const AUTO_INTERVAL_MS = 3800;
const AUTO_COOLDOWN_MS = 8000;

function sampleCurve(table: readonly number[], dist: number): number {
  const last = table.length - 1;
  if (dist <= 0) return table[0];
  if (dist >= last) return table[last];
  const lo = Math.floor(dist);
  const frac = dist - lo;
  return table[lo] + (table[lo + 1] - table[lo]) * frac;
}

function wrapSigned(raw: number, n: number): number {
  const m = (((raw + n / 2) % n) + n) % n;
  return m - n / 2;
}

function mod(value: number, n: number): number {
  return ((value % n) + n) % n;
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

function computeStepPx(): number {
  if (typeof window === "undefined") return 180;
  if (window.innerWidth <= 800) return window.innerWidth * 0.27;
  return Math.max(96, Math.min(window.innerWidth * 0.148, 206));
}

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
  const prevZRef = useRef<number[]>([]);
  const stepPxRef = useRef(180);

  // Continuous physics state (unbounded real offset; zero React re-renders per frame)
  const offsetRef = useRef(0);
  const velocityRef = useRef(0);
  const targetRef = useRef(0);
  const activeRef = useRef(0);
  const rafRef = useRef<number | null>(null);
  const lastFrameRef = useRef(0);

  // Auto-rotation state (disabled during interaction + cooled down for AUTO_COOLDOWN_MS after settle)
  const holdRef = useRef(false);
  const inViewRef = useRef(true);
  const cooldownUntilRef = useRef(0);
  const autoTimerRef = useRef<number | null>(null);
  const stepByRef = useRef<(delta: number, manual?: boolean) => void>(() => {});

  // Pointer drag state
  const dragActiveRef = useRef(false);
  const dragPointerIdRef = useRef<number | null>(null);
  const dragStartXRef = useRef(0);
  const dragLastXRef = useRef(0);
  const swipedRef = useRef(false);
  const dragSamplesRef = useRef<Array<{ x: number; t: number }>>([]);

  // Trackpad / wheel momentum state
  const wheelActiveRef = useRef(false);
  const wheelSettleTimerRef = useRef(0);
  const wheelLastTimeRef = useRef(0);
  const wheelVelRef = useRef(0);

  const clearHighlightRef = useRef<() => void>(() => {});

  const n = entries.length;

  const setMovingDom = useCallback((moving: boolean) => {
    deskRef.current?.classList.toggle("is-moving", moving);
  }, []);

  const setGlidingDom = useCallback((gliding: boolean) => {
    folioRef.current?.classList.toggle("is-gliding", gliding);
  }, []);

  const setDraggingDom = useCallback((dragging: boolean) => {
    deskRef.current?.classList.toggle("is-dragging", dragging);
  }, []);

  const cancelAutoRotate = useCallback(() => {
    if (autoTimerRef.current !== null) {
      window.clearTimeout(autoTimerRef.current);
      autoTimerRef.current = null;
    }
  }, []);

  const scheduleAutoRotate = useCallback(
    (delayMs?: number) => {
      function arm(nextDelayMs?: number) {
        cancelAutoRotate();
        if (typeof window === "undefined") return;
        if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

        const remainingCooldown = Math.max(0, cooldownUntilRef.current - Date.now());
        const wait = Math.max(nextDelayMs ?? AUTO_INTERVAL_MS, remainingCooldown);

        autoTimerRef.current = window.setTimeout(() => {
          autoTimerRef.current = null;
          if (!inViewRef.current) return;
          if (
            document.hidden ||
            holdRef.current ||
            dragActiveRef.current ||
            wheelActiveRef.current ||
            rafRef.current !== null ||
            (folioRef.current && folioRef.current.contains(document.activeElement)) ||
            Date.now() < cooldownUntilRef.current
          ) {
            arm(AUTO_INTERVAL_MS);
            return;
          }
          stepByRef.current(1, false);
        }, wait);
      }

      arm(delayMs);
    },
    [cancelAutoRotate],
  );

  const touchInteractionCooldown = useCallback(() => {
    cooldownUntilRef.current = Date.now() + AUTO_COOLDOWN_MS;
    cancelAutoRotate();
  }, [cancelAutoRotate]);

  /**
   * Pure GPU-composited transform pass: writes only `transform` (translate3d + scale)
   * and updates `zIndex` only when its integer bucket changes. Never triggers React
   * re-renders or SVG fill/filter repaints while moving.
   */
  const applyLayout = useCallback(
    (offset: number) => {
      const stepPx = stepPxRef.current;
      for (let i = 0; i < n; i++) {
        const el = plateRefs.current[i];
        if (!el) continue;
        const place = wrapSigned(i - offset, n);
        const dist = Math.abs(place);
        const xPx = Math.sign(place) * sampleCurve(SPREAD, dist) * stepPx;
        const scale = sampleCurve(SCALES, dist);
        el.style.transform = `translate3d(${xPx.toFixed(2)}px, 0, 0) scale(${scale.toFixed(4)})`;

        const nextZ = Math.round(30 - dist * 4);
        if (prevZRef.current[i] !== nextZ) {
          prevZRef.current[i] = nextZ;
          el.style.zIndex = String(nextZ);
        }
      }
    },
    [n],
  );

  const commitActive = useCallback(
    (offset: number) => {
      const nextActive = mod(Math.round(offset), n);
      if (nextActive !== activeRef.current) {
        activeRef.current = nextActive;
        setActive(nextActive);
      }
    },
    [n],
  );

  const stopSpring = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const springTo = useCallback(
    (target: number, initialVelocity = 0, omega = 11.5, manual = true) => {
      stopSpring();
      targetRef.current = target;
      velocityRef.current = initialVelocity;

      if (manual) {
        touchInteractionCooldown();
      } else {
        cancelAutoRotate();
      }

      if (
        typeof window !== "undefined" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ) {
        offsetRef.current = target;
        velocityRef.current = 0;
        applyLayout(target);
        setGlidingDom(false);
        commitActive(target);
        setMovingDom(false);
        scheduleAutoRotate(manual ? AUTO_COOLDOWN_MS : AUTO_INTERVAL_MS);
        return;
      }

      setMovingDom(true);
      setGlidingDom(true);
      let revealed = false;
      lastFrameRef.current = performance.now();

      const tick = (now: number) => {
        const dt = Math.min(Math.max((now - lastFrameRef.current) / 1000, 0.001), 0.05);
        lastFrameRef.current = now;

        const disp = offsetRef.current - targetRef.current;
        const v = velocityRef.current;
        const decay = Math.exp(-omega * dt);
        const c2 = v + omega * disp;
        const nextDisp = (disp + c2 * dt) * decay;
        const nextV = (v - omega * c2 * dt) * decay;

        offsetRef.current = targetRef.current + nextDisp;
        velocityRef.current = nextV;
        applyLayout(offsetRef.current);

        // Reveal settled caption & remove gliding class in the exact same tick so opacity + translate stay 100% locked
        if (!revealed && Math.abs(nextDisp) < 0.045 && Math.abs(nextV) < 0.4) {
          revealed = true;
          setGlidingDom(false);
          commitActive(targetRef.current);
        }

        if (Math.abs(nextDisp) < 0.0015 && Math.abs(nextV) < 0.01) {
          offsetRef.current = targetRef.current;
          velocityRef.current = 0;
          applyLayout(offsetRef.current);
          if (!revealed) {
            setGlidingDom(false);
            commitActive(offsetRef.current);
          }
          rafRef.current = null;
          setMovingDom(false);
          if (manual) {
            cooldownUntilRef.current = Date.now() + AUTO_COOLDOWN_MS;
          }
          scheduleAutoRotate(manual ? AUTO_COOLDOWN_MS : AUTO_INTERVAL_MS);
          return;
        }

        rafRef.current = window.requestAnimationFrame(tick);
      };

      rafRef.current = window.requestAnimationFrame(tick);
    },
    [
      applyLayout,
      cancelAutoRotate,
      commitActive,
      scheduleAutoRotate,
      setGlidingDom,
      setMovingDom,
      stopSpring,
      touchInteractionCooldown,
    ],
  );

  const goToIndex = useCallback(
    (index: number, manual = true) => {
      const base = rafRef.current !== null ? targetRef.current : offsetRef.current;
      const delta = wrapSigned(index - mod(Math.round(base), n), n);
      springTo(Math.round(base) + delta, velocityRef.current, 12, manual);
    },
    [n, springTo],
  );

  const stepBy = useCallback(
    (delta: number, manual = true) => {
      const base = rafRef.current !== null ? targetRef.current : Math.round(offsetRef.current);
      springTo(base + delta, velocityRef.current, 12, manual);
    },
    [springTo],
  );

  useEffect(() => {
    stepByRef.current = stepBy;
  }, [stepBy]);

  // Initial synchronous layout commit + resize stepPx cache
  useLayoutEffect(() => {
    stepPxRef.current = computeStepPx();
    applyLayout(offsetRef.current);

    function onResize() {
      stepPxRef.current = computeStepPx();
      applyLayout(offsetRef.current);
    }

    window.addEventListener("resize", onResize, { passive: true });
    return () => window.removeEventListener("resize", onResize);
  }, [applyLayout]);

  // Start auto-rotation scheduler, pause offscreen animations, & clean up on unmount
  useEffect(() => {
    const folio = folioRef.current;
    const io =
      folio && typeof IntersectionObserver !== "undefined"
        ? new IntersectionObserver(
            (entries) => {
              for (const entry of entries) {
                const visible = entry.isIntersecting;
                inViewRef.current = visible;
                folio.classList.toggle("is-offscreen", !visible);
                if (!visible) {
                  cancelAutoRotate();
                } else if (
                  !holdRef.current &&
                  !dragActiveRef.current &&
                  !wheelActiveRef.current &&
                  rafRef.current === null
                ) {
                  scheduleAutoRotate(AUTO_INTERVAL_MS);
                }
              }
            },
            { rootMargin: "120px 0px" },
          )
        : null;
    if (folio && io) io.observe(folio);

    scheduleAutoRotate(AUTO_INTERVAL_MS);
    return () => {
      io?.disconnect();
      folio?.classList.remove("is-offscreen");
      stopSpring();
      cancelAutoRotate();
      window.clearTimeout(wheelSettleTimerRef.current);
      clearHighlightRef.current();
    };
  }, [cancelAutoRotate, scheduleAutoRotate, stopSpring]);

  // Keyboard ArrowLeft / ArrowRight works whenever the carousel is in view (no prior click required)
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;

      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable ||
          target.closest('[role="tablist"], [role="dialog"]'))
      ) {
        return;
      }
      if (document.querySelector('[role="dialog"]')) return;

      const folio = folioRef.current;
      if (!folio) return;
      const rect = folio.getBoundingClientRect();
      if (rect.bottom <= 60 || rect.top >= window.innerHeight - 40) return;

      e.preventDefault();
      const dir = e.key === "ArrowRight" ? 1 : -1;
      stepBy(dir, true);

      if (deskRef.current && target && deskRef.current.contains(target)) {
        const next = mod(Math.round(targetRef.current), n);
        plateRefs.current[next]?.focus({ preventScroll: true });
      }
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [n, stepBy]);

  // Continuous 1:1 horizontal trackpad / wheel swipe (zero React re-renders mid-scroll)
  useEffect(() => {
    const folio = folioRef.current;
    if (!folio) return;

    function onWheel(e: WheelEvent) {
      if (Math.abs(e.deltaX) <= Math.abs(e.deltaY) || Math.abs(e.deltaX) < 1) {
        return;
      }
      e.preventDefault();
      touchInteractionCooldown();
      stopSpring();

      if (!wheelActiveRef.current) {
        wheelActiveRef.current = true;
        setMovingDom(true);
        setGlidingDom(true);
      }

      const rawDx = e.deltaMode === 1 ? e.deltaX * 28 : e.deltaX;
      const deltaItems = (rawDx / stepPxRef.current) * 1.15;
      offsetRef.current += deltaItems;
      applyLayout(offsetRef.current);

      const now = performance.now();
      const dt = Math.max((now - wheelLastTimeRef.current) / 1000, 0.008);
      wheelLastTimeRef.current = now;
      if (dt < 0.12) {
        const instVel = clamp(deltaItems / dt, -30, 30);
        wheelVelRef.current = wheelVelRef.current * 0.45 + instVel * 0.55;
      } else {
        wheelVelRef.current = clamp(deltaItems * 10, -20, 20);
      }

      window.clearTimeout(wheelSettleTimerRef.current);
      wheelSettleTimerRef.current = window.setTimeout(() => {
        wheelActiveRef.current = false;
        const residualVel = wheelVelRef.current;
        wheelVelRef.current = 0;
        const carry = Math.abs(residualVel) > 1.2 ? clamp(residualVel * 0.08, -1, 1) : 0;
        const snapTarget = Math.round(offsetRef.current + carry);
        springTo(snapTarget, clamp(residualVel * 0.35, -8, 8), 12, true);
      }, 100);
    }

    folio.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      folio.removeEventListener("wheel", onWheel);
      window.clearTimeout(wheelSettleTimerRef.current);
    };
  }, [applyLayout, setGlidingDom, setMovingDom, springTo, stopSpring, touchInteractionCooldown]);

  function finishDrag(e: React.PointerEvent<HTMLDivElement>, cancelled: boolean) {
    if (!dragActiveRef.current || dragPointerIdRef.current !== e.pointerId) return;

    dragActiveRef.current = false;
    dragPointerIdRef.current = null;
    setDraggingDom(false);

    if (deskRef.current?.hasPointerCapture(e.pointerId)) {
      deskRef.current.releasePointerCapture(e.pointerId);
    }

    if (!swipedRef.current) {
      setMovingDom(false);
      setGlidingDom(false);
      scheduleAutoRotate(AUTO_COOLDOWN_MS);
      return;
    }

    if (cancelled) {
      springTo(Math.round(offsetRef.current), 0, 11.5, true);
      return;
    }

    // Compute release velocity from recent pointer samples (last ~95ms)
    const now = performance.now();
    const samples = dragSamplesRef.current.filter((s) => now - s.t <= 95);
    let velocityItemsPerSec = 0;
    if (samples.length >= 2) {
      const oldest = samples[0];
      const newest = samples[samples.length - 1];
      const dtSec = (newest.t - oldest.t) / 1000;
      if (dtSec > 0.005) {
        const dx = newest.x - oldest.x;
        velocityItemsPerSec = clamp(-dx / stepPxRef.current / dtSec, -28, 28);
      }
    }

    // Project target proportionally to flick velocity so fast flicks jump multiple items smoothly
    const projection = clamp(velocityItemsPerSec * 0.28, -5.4, 5.4);
    const snapTarget = Math.round(offsetRef.current + projection);
    springTo(snapTarget, velocityItemsPerSec, 10.5, true);
  }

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
        if (e.pointerType === "mouse") {
          holdRef.current = true;
          cancelAutoRotate();
        }
      }}
      onPointerLeave={() => {
        holdRef.current = false;
        if (!dragActiveRef.current && !wheelActiveRef.current && rafRef.current === null) {
          scheduleAutoRotate(AUTO_INTERVAL_MS);
        }
      }}
    >
      <div
        ref={deskRef}
        className="fn-desk"
        onPointerDown={(e) => {
          if (e.pointerType === "mouse" && e.button !== 0) return;
          touchInteractionCooldown();
          stopSpring();
          wheelActiveRef.current = false;
          window.clearTimeout(wheelSettleTimerRef.current);
          dragActiveRef.current = true;
          dragPointerIdRef.current = e.pointerId;
          dragStartXRef.current = e.clientX;
          dragLastXRef.current = e.clientX;
          swipedRef.current = false;
          dragSamplesRef.current = [{ x: e.clientX, t: performance.now() }];
        }}
        onPointerMove={(e) => {
          if (!dragActiveRef.current || dragPointerIdRef.current !== e.pointerId) return;
          const now = performance.now();
          const totalDx = e.clientX - dragStartXRef.current;

          if (!swipedRef.current && Math.abs(totalDx) > 6) {
            swipedRef.current = true;
            setDraggingDom(true);
            setMovingDom(true);
            setGlidingDom(true);
            try {
              deskRef.current?.setPointerCapture(e.pointerId);
            } catch {
              // ignore if capture is unavailable
            }
          }

          if (swipedRef.current) {
            const stepDx = e.clientX - dragLastXRef.current;
            offsetRef.current -= stepDx / stepPxRef.current;
            applyLayout(offsetRef.current);
          }

          dragLastXRef.current = e.clientX;
          dragSamplesRef.current.push({ x: e.clientX, t: now });
          if (dragSamplesRef.current.length > 8) {
            dragSamplesRef.current.shift();
          }
        }}
        onPointerCancel={(e) => finishDrag(e, true)}
        onPointerUp={(e) => finishDrag(e, false)}
        onClickCapture={(e) => {
          if (swipedRef.current && e.detail > 0) {
            e.stopPropagation();
          }
          swipedRef.current = false;
        }}
      >
        {entries.map((entry, i) => {
          const isPressed = i === active;
          const initPlace = wrapSigned(i, n);
          const initDist = Math.abs(initPlace);
          const initPos = (Math.sign(initPlace) * sampleCurve(SPREAD, initDist)).toFixed(4);
          const initScale = sampleCurve(SCALES, initDist).toFixed(4);
          const initZ = Math.round(30 - initDist * 4);
          return (
            <button
              key={entry.id}
              type="button"
              ref={(el) => {
                plateRefs.current[i] = el;
              }}
              className="fn-plate"
              style={
                {
                  "--init-pos": initPos,
                  "--init-scale": initScale,
                  "--init-z": initZ,
                } as React.CSSProperties
              }
              aria-label={entry.name}
              aria-controls="fn-plate-caption"
              aria-pressed={isPressed}
              tabIndex={isPressed ? 0 : -1}
              onClick={() => goToIndex(i, true)}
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
          onClick={() => stepBy(-1, true)}
        >
          <ArrowRight aria-hidden="true" />
        </button>

        <div className="fn-callout" id="fn-plate-caption" aria-live="polite">
          <div className="fn-callout-body">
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
          onClick={() => stepBy(1, true)}
        >
          <ArrowRight aria-hidden="true" />
        </button>
      </div>
    </section>
  );
}
