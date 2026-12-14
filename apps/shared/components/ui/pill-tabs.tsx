import { Liquid } from "liquid-gooey";

import { LiquidThumb, useTrackedRect } from "@ageval/shared/components/liquid-thumb";
import { liquidGroup } from "@ageval/shared/lib/liquid";
import {
  focusWithoutScroll,
  preventTabFocusScroll,
} from "@ageval/shared/lib/scroll-port";
import { cn } from "@ageval/shared/lib/utils";
import { useRef } from "react";

type Item<T extends string> = { id: T; label: string };

export function PillTabs<T extends string>({
  items,
  value,
  onChange,
  ariaLabel,
  className,
}: {
  items: readonly Item<T>[];
  value: T;
  onChange: (id: T) => void;
  ariaLabel: string;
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
    <Liquid
      ref={listRef}
      {...liquidGroup}
      fill="var(--viewer-card)"
      role="tablist"
      aria-label={ariaLabel}
      className={cn(
        "relative inline-flex shrink-0 rounded-[5px] border border-hairline bg-canvas-soft p-0.5",
        className,
      )}
    >
      <LiquidThumb bar={bar} ready={ready} />
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          data-tab-id={item.id}
          aria-selected={value === item.id}
          onMouseDown={preventTabFocusScroll}
          onClick={(e) => {
            focusWithoutScroll(e.currentTarget);
            onChange(item.id);
          }}
          className={cn(
            "relative z-10 rounded-[4px] px-2.5 py-0.5 text-[11.5px]",
            "transition-colors duration-200 ease-smooth",
            value === item.id
              ? "font-semibold text-ink"
              : "text-body hover:text-ink",
          )}
        >
          {item.label}
        </button>
      ))}
    </Liquid>
  );
}
