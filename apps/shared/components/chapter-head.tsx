import type { CSSProperties, ReactNode } from "react";

import { cn } from "@ageval/shared/lib/utils";

const CHAPTER_TONE_VARS = [
  "var(--viewer-tone-setup)",
  "var(--viewer-tone-exec)",
  "var(--viewer-tone-evidence)",
  "var(--viewer-tone-note)",
] as const;

export function chapterToneVar(index: number): string {
  const safe = Number.isFinite(index) ? Math.abs(Math.trunc(index)) : 0;
  return CHAPTER_TONE_VARS[safe % CHAPTER_TONE_VARS.length];
}

export function formatChapterNumber(index: number): string {
  const safe = Number.isFinite(index) ? Math.max(0, Math.trunc(index)) : 0;
  return String(safe + 1).padStart(2, "0");
}

/**
 * Editorial Field Notes chapter header: italic serif numeral + optional mark +
 * serif title + badge + muted description + tinted horizontal rule + mono count.
 */
export function ChapterGroupHead({
  index,
  mark,
  title,
  badge,
  description,
  count,
  countSuffix,
  className,
}: {
  index?: number;
  mark?: ReactNode;
  title: ReactNode;
  badge?: ReactNode;
  description?: string | null;
  count?: number;
  countSuffix?: string;
  className?: string;
}) {
  const tone = chapterToneVar(index ?? 0);
  const style = { ["--chapter-tone" as string]: tone } as CSSProperties;

  return (
    <div
      className={cn("flex min-h-8 items-center gap-2.5", className)}
      style={style}
    >
      {index != null ? (
        <span
          aria-hidden
          className="shrink-0 font-serif text-[22px] italic font-medium leading-none"
          style={{ color: "var(--chapter-tone)" }}
        >
          {formatChapterNumber(index)}
        </span>
      ) : null}
      {mark ? <span className="shrink-0">{mark}</span> : null}
      <h3 className="shrink-0 font-serif text-[20px] font-bold leading-snug tracking-[-0.022em] text-ink">
        {title}
      </h3>
      {badge ? <span className="shrink-0">{badge}</span> : null}
      {description ? (
        <span
          className="hidden min-w-0 max-w-[36ch] truncate text-[13px] text-mute sm:block"
          title={description}
        >
          {description}
        </span>
      ) : null}
      <span
        aria-hidden
        className="h-px min-w-4 flex-1"
        style={{
          background: "color-mix(in srgb, var(--chapter-tone) 34%, transparent)",
        }}
      />
      {count != null ? (
        <span className="shrink-0 font-mono text-[11.5px] text-mute tabular-nums">
          {count}
          {countSuffix ? ` ${countSuffix}` : ""}
        </span>
      ) : null}
    </div>
  );
}
