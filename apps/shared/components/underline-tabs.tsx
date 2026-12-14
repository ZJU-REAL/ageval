import { useRef } from "react";
import type { LucideIcon } from "lucide-react";

import type { NavGlyph } from "@ageval/shared/components/empty-state";
import { useTrackedRect } from "@ageval/shared/components/liquid-thumb";
import {
  focusWithoutScroll,
  preventTabFocusScroll,
} from "@ageval/shared/lib/scroll-port";
import { cn } from "@ageval/shared/lib/utils";

type Item<T extends string> = {
  id: T;
  label: string;
  icon?: LucideIcon;
  /** Sidebar glyph token: paints the icon only (`nav-*`), not the label. */
  glyph?: NavGlyph;
  /** Applied to the icon only (selected / hover tone). Label stays body/mute. */
  iconClassName?: string;
};

/**
 * Editorial Field Notes underline tabs: hairline bottom rule with a sliding
 * terracotta active indicator (matching website landing tabs).
 */
export function UnderlineTabs<T extends string>({
  items,
  value,
  onChange,
  ariaLabel,
  size = "md",
  className,
}: {
  items: readonly Item<T>[];
  value: T;
  onChange: (id: T) => void;
  ariaLabel: string;
  size?: "md" | "sm";
  className?: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const itemsKey = items.map((item) => item.id).join("\0");
  const { bar, ready } = useTrackedRect(
    listRef,
    '[aria-selected="true"]',
    `${value}\0${itemsKey}`,
  );

  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={ariaLabel}
      className={cn(
        "relative inline-flex flex-wrap items-center gap-1 border-b border-hairline-soft",
        className,
      )}
    >
      {bar.w > 0 ? (
        <span
          aria-hidden
          className={cn(
            "pointer-events-none absolute -bottom-px left-0 h-[2px] rounded-full bg-accent",
            ready &&
              "motion-safe:transition-[transform,width] motion-safe:duration-200 motion-safe:ease-smooth",
          )}
          style={{
            width: Math.max(0, bar.w - 12),
            transform: `translateX(${bar.x + 6}px)`,
          }}
        />
      ) : null}
      {items.map((item) => {
        const selected = value === item.id;
        const Icon = item.icon;
        const toneIcon = Boolean(item.iconClassName);
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            data-tab-id={item.id}
            aria-selected={selected}
            onMouseDown={preventTabFocusScroll}
            onClick={(e) => {
              focusWithoutScroll(e.currentTarget);
              onChange(item.id);
            }}
            className={cn(
              "group relative z-10 inline-flex items-center gap-1.5 text-[13.5px] font-medium",
              "transition-colors duration-150 ease-smooth focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70 focus-visible:rounded-[4px]",
              size === "sm" ? "h-8 px-2.5" : "h-9 px-3",
              selected
                ? cn("font-semibold", toneIcon ? "text-body" : "text-ink")
                : cn("text-body hover:text-ink", toneIcon && "hover:text-body"),
            )}
          >
            {Icon ? (
              item.glyph ? (
                <span data-nav-glyph={item.glyph} className="inline-flex shrink-0">
                  <Icon className="h-[15px] w-[15px]" aria-hidden />
                </span>
              ) : (
                <Icon
                  strokeWidth={selected ? 2.4 : 2}
                  className={cn(
                    "size-[15px] shrink-0 transition-[color,stroke-width] duration-200 ease-smooth",
                    item.iconClassName,
                  )}
                  aria-hidden
                />
              )
            ) : null}
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
