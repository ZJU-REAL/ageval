"use client";

import { ArrowUp } from "lucide-react";

export function BackToTop({ label }: { label: string }) {
  function scrollToTop() {
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({ top: 0, behavior: reducedMotion ? "instant" : "smooth" });
  }

  return (
    <div className="fn-return">
      <button type="button" onClick={scrollToTop}>
        <span>{label}</span>
        <ArrowUp aria-hidden="true" />
      </button>
    </div>
  );
}
