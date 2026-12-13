"use client";

import { useEffect } from "react";

const REVEAL_SELECTOR =
  ".fn-chapter-head, .fn-idea, .fn-faq-item, .fn-back-to-top, .fn-footer-inner";

/**
 * Progressive top-to-bottom scroll reveal for below-the-fold landing blocks.
 * Above-the-fold Hero elements animate via pure CSS on initial paint; blocks
 * below the initial fold fade up smoothly once as they enter the viewport.
 */
export function ScrollReveal() {
  useEffect(() => {
    const root = document.querySelector<HTMLElement>(".ageval-landing");
    if (!root || typeof IntersectionObserver === "undefined") return;

    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const nodes = Array.from(root.querySelectorAll<HTMLElement>(REVEAL_SELECTOR));
    if (nodes.length === 0) return;

    const foldY = window.innerHeight * 0.96;
    const pending = new Set<HTMLElement>();
    const cleanupTimers = new Map<HTMLElement, number>();

    for (const el of nodes) {
      if (el.getBoundingClientRect().top >= foldY) {
        el.setAttribute("data-reveal", "pending");
        pending.add(el);
      }
    }

    if (pending.size === 0) return;

    function finishElement(el: HTMLElement) {
      const timer = cleanupTimers.get(el);
      if (timer !== undefined) {
        window.clearTimeout(timer);
        cleanupTimers.delete(el);
      }
      el.removeAttribute("data-reveal");
      el.style.removeProperty("--reveal-delay");
    }

    function revealElement(el: HTMLElement, delayMs: number) {
      if (!pending.delete(el)) return;
      io.unobserve(el);

      if (delayMs > 0) {
        el.style.setProperty("--reveal-delay", `${delayMs}ms`);
      }
      el.setAttribute("data-reveal", "visible");

      const onEnd = (event: TransitionEvent) => {
        if (event.target !== el || event.propertyName !== "opacity") return;
        el.removeEventListener("transitionend", onEnd);
        finishElement(el);
      };
      el.addEventListener("transitionend", onEnd);

      const fallback = window.setTimeout(() => {
        el.removeEventListener("transitionend", onEnd);
        finishElement(el);
      }, 950 + delayMs);
      cleanupTimers.set(el, fallback);
    }

    const io = new IntersectionObserver(
      (entries) => {
        const entering = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);

        if (entering.length === 0) return;

        const twoColumn = window.innerWidth > 760;

        entering.forEach((entry, idx) => {
          const el = entry.target as HTMLElement;
          const isRightCol =
            twoColumn &&
            el.classList.contains("fn-idea") &&
            Array.prototype.indexOf.call(el.parentElement?.children ?? [], el) % 2 === 1;
          const delay = Math.max(isRightCol ? 95 : 0, Math.min(idx * 55, 220));
          revealElement(el, delay);
        });

        // If the user scrolled quickly past earlier elements, clear them too
        for (const el of Array.from(pending)) {
          if (el.getBoundingClientRect().bottom <= 0) {
            revealElement(el, 0);
          }
        }
      },
      { threshold: 0.08, rootMargin: "0px 0px -32px 0px" },
    );

    for (const el of pending) io.observe(el);

    function revealInOrAboveViewport() {
      const limit = window.innerHeight * 1.02;
      for (const el of Array.from(pending)) {
        if (el.getBoundingClientRect().top < limit) {
          revealElement(el, 0);
        }
      }
    }

    window.addEventListener("hashchange", revealInOrAboveViewport);

    return () => {
      io.disconnect();
      window.removeEventListener("hashchange", revealInOrAboveViewport);
      for (const timer of cleanupTimers.values()) window.clearTimeout(timer);
      cleanupTimers.clear();
      for (const el of nodes) {
        el.removeAttribute("data-reveal");
        el.style.removeProperty("--reveal-delay");
      }
    };
  }, []);

  return null;
}
