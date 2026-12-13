"use client";

import { useEffect, useRef } from "react";
import { useTheme } from "next-themes";
import type { SiteLocale } from "@/lib/i18n";

type KineticTitleProps = {
  lang: SiteLocale;
  lines: readonly [string, string];
  highlights: readonly [string, string];
};

function renderGlyphs(text: string, prefix: string) {
  return text.split(/( +)/).map((token, tokenIdx) => {
    if (!token) return null;
    if (/^ +$/.test(token)) return token;
    return (
      <span key={`${prefix}-w${tokenIdx}`} className="fn-word">
        {Array.from(token).map((ch, idx) => (
          <i key={`${prefix}-w${tokenIdx}-${idx}`}>
            <strong className="fn-letter">{ch}</strong>
          </i>
        ))}
      </span>
    );
  });
}

function renderLine(text: string, highlights: readonly [string, string], rowIndex: number) {
  const [first, second] = highlights;
  const escaped = [first, second]
    .filter(Boolean)
    .map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (escaped.length === 0) return renderGlyphs(text, `r${rowIndex}`);
  const parts = text.split(new RegExp(`(${escaped.join("|")})`));
  return parts.map((part, idx) => {
    if (!part) return null;
    if (part === first) {
      return (
        <em key={`em-${rowIndex}-${idx}`} className="fn-em-first">
          {renderGlyphs(part, `r${rowIndex}p${idx}`)}
        </em>
      );
    }
    if (part === second) {
      return (
        <em key={`em-${rowIndex}-${idx}`} className="fn-em-second">
          {renderGlyphs(part, `r${rowIndex}p${idx}`)}
        </em>
      );
    }
    return (
      <span key={`tx-${rowIndex}-${idx}`} className="fn-inline">
        {renderGlyphs(part, `r${rowIndex}p${idx}`)}
      </span>
    );
  });
}

export function KineticTitle({ lang, lines, highlights }: KineticTitleProps) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  const { resolvedTheme } = useTheme();
  const isZh = lang === "zh-CN";

  useEffect(() => {
    const heading = headingRef.current;
    if (!heading) return;

    const letters = Array.from(heading.querySelectorAll<HTMLElement>("i"));
    if (letters.length === 0) return;

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let current = Math.min(isZh ? 3 : 18, letters.length - 1);
    let pointerOver = false;
    let inView = true;

    function select(index: number) {
      const el = letters[index];
      if (!el) return;
      current = index;

      const css = getComputedStyle(el);
      const size = parseFloat(css.fontSize);
      const h = el.offsetHeight;
      const w = el.offsetWidth;
      const fontWeight = css.fontWeight;
      const fontFamily = css.fontFamily;
      const inkColor = css.color;
      if (!size || !h || !w) return;

      const prev = heading?.querySelector<HTMLElement>(".fn-picked");
      prev?.classList.remove("fn-picked");
      prev?.querySelector("canvas")?.remove();
      prev?.querySelector(".fn-frame")?.remove();

      const cv = document.createElement("canvas");
      const ctx = cv.getContext("2d");
      if (!ctx) return;

      const ratio = Math.max(2, window.devicePixelRatio || 1);
      const px = 0.17 * size;
      const py = 0.13 * size;
      cv.width = Math.round((w + px * 2) * ratio);
      cv.height = Math.round((h + py * 2) * ratio);
      cv.style.width = `${w + px * 2}px`;
      cv.style.height = `${h + py * 2}px`;

      ctx.scale(ratio, ratio);
      ctx.font = `${fontWeight} ${size}px ${fontFamily}`;
      const text = el.textContent ?? "";
      const m = ctx.measureText(text);
      const y = py + (h + m.fontBoundingBoxAscent - m.fontBoundingBoxDescent) / 2;
      ctx.lineWidth = Math.max(0.95, size * 0.019);
      ctx.setLineDash([0.04 * size, 0.025 * size]);
      ctx.strokeStyle = inkColor;
      ctx.fillStyle = inkColor;
      ctx.globalAlpha = 0.09;
      ctx.fillText(text, px, y);
      ctx.globalAlpha = 1;
      ctx.strokeText(text, px, y);

      el.classList.add("fn-picked");
      el.append(cv);
      el.insertAdjacentHTML("beforeend", '<div class="fn-frame"><b></b><b></b><b></b><b></b></div>');
    }

    // Initial selection on next frame so webfonts & layout are measured accurately
    const raf = requestAnimationFrame(() => select(current));

    function onPointerMove(e: PointerEvent) {
      const target = (e.target as HTMLElement | null)?.closest<HTMLElement>("i");
      const idx = target ? letters.indexOf(target) : -1;
      if (idx >= 0) {
        pointerOver = true;
        if (idx !== current) select(idx);
      }
    }

    function onPointerLeave() {
      pointerOver = false;
    }

    heading.addEventListener("pointermove", onPointerMove);
    heading.addEventListener("pointerleave", onPointerLeave);

    const ro = new ResizeObserver(() => select(current));
    ro.observe(heading);

    // Re-render canvas ink color when html.dark toggles before React finishes or independently
    const mo = new MutationObserver(() => requestAnimationFrame(() => select(current)));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });

    const io =
      typeof IntersectionObserver !== "undefined"
        ? new IntersectionObserver(
            (entries) => {
              for (const entry of entries) {
                inView = entry.isIntersecting;
              }
            },
            { rootMargin: "80px 0px" },
          )
        : null;
    io?.observe(heading);

    const timer = window.setInterval(() => {
      if (inView && !pointerOver && !reducedMotion.matches && !document.hidden) {
        select((current + 1) % letters.length);
      }
    }, 1170);

    return () => {
      cancelAnimationFrame(raf);
      window.clearInterval(timer);
      io?.disconnect();
      ro.disconnect();
      mo.disconnect();
      heading.removeEventListener("pointermove", onPointerMove);
      heading.removeEventListener("pointerleave", onPointerLeave);
    };
  }, [isZh, resolvedTheme]);

  return (
    <h1
      ref={headingRef}
      className="fn-live"
      aria-label={lines.join(isZh ? "" : " ")}
    >
      {lines.map((row, rowIndex) => (
        <span key={rowIndex} className="fn-live-row" aria-hidden="true">
          {renderLine(row, highlights, rowIndex)}
        </span>
      ))}
    </h1>
  );
}
