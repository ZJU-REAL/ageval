import type { KeyboardEvent, ReactNode } from "react";

import { cn } from "@ageval/shared/lib/utils";

/**
 * Borderless divider-ruled waterfall grid shared by Hub and Viewer plugin/agent catalogs.
 * Migrated from Editorial 2E to harmonize with 2B's warm archival paper palette.
 */
export function CatalogWaterfallGrid({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("catalog-waterfall-grid", className)}>{children}</div>
  );
}

export function CatalogWaterfallCard({
  index,
  title,
  mark,
  badge,
  description,
  fallbackDescription,
  footerLeft,
  footerRight,
  onOpen,
  className,
}: {
  index: number;
  title: string;
  mark?: ReactNode;
  badge?: ReactNode;
  description?: string | null;
  fallbackDescription?: string;
  footerLeft?: ReactNode;
  footerRight?: ReactNode;
  onOpen: () => void;
  className?: string;
}) {
  const serial = String(index + 1).padStart(2, "0");
  const hasFooter = footerLeft != null || footerRight != null;

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onOpen();
    }
  }

  return (
    <article
      tabIndex={0}
      role="link"
      aria-label={title}
      onClick={onOpen}
      onKeyDown={onKeyDown}
      className={cn(
        "catalog-waterfall-card group flex h-full flex-col gap-3 px-5 py-5 text-left",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/60",
        "cursor-pointer",
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-2.5">
        {mark ? <span className="shrink-0">{mark}</span> : null}
        <p className="min-w-0 truncate font-serif text-[18px] font-extrabold leading-snug tracking-[-0.02em] text-ink transition-colors duration-200 group-hover:text-link">
          {title}
        </p>
        {badge ? <span className="shrink-0">{badge}</span> : null}
        <span className="ml-auto inline-grid shrink-0 items-center justify-items-end">
          <span
            aria-hidden
            className="col-start-1 row-start-1 font-mono text-[11px] tracking-[0.06em] text-mute transition-opacity duration-150 group-hover:opacity-0 group-focus-visible:opacity-0"
          >
            {serial}
          </span>
          <span
            aria-hidden
            className="col-start-1 row-start-1 text-[11.5px] font-semibold text-accent opacity-0 -translate-x-1 transition-[opacity,transform] duration-200 ease-smooth group-hover:opacity-100 group-hover:translate-x-0 group-focus-visible:opacity-100 group-focus-visible:translate-x-0"
          >
            Open →
          </span>
        </span>
      </div>

      <p
        className={cn(
          "h-[3.75rem] line-clamp-3 text-[13px] leading-5",
          description ? "text-body" : "text-mute",
        )}
        title={description ?? undefined}
      >
        {description ? description : fallbackDescription ?? "\u00a0"}
      </p>

      {hasFooter ? (
        <div className="mt-auto flex items-end justify-between gap-2 border-t border-dashed border-hairline pt-2.5">
          {footerLeft ?? <span />}
          {footerRight ?? <span />}
        </div>
      ) : null}
    </article>
  );
}
