import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import * as React from "react";

import { cn } from "@ageval/shared/lib/utils";

/**
 * Quiet hover shared with tabs and subtle toolbar actions.
 * Fade comes from `squish` (180ms). Do not restate these utilities at a call site.
 */
export const quietHoverClass =
  "text-body hover:bg-ink/[0.05] hover:text-ink";

/**
 * Sidebar and Viewer header sit on warm archival `bg-sidebar`.
 * Subtle ink wash keeps idle hover legible on both light & dark paper.
 */
export const sidebarHoverClass = "hover:bg-ink/[0.045] hover:text-ink";

/** One hairline group on muted archival paper; active choice rises as a crisp paper chip. */
const segmentGroupClass =
  "inline-flex shrink-0 items-center gap-0.5 rounded-[5px] border border-hairline bg-canvas-soft p-0.5";

const segmentItemClass =
  "rounded-[4px] px-2.5 py-1 text-[13px] font-medium transition-colors duration-150 ease-smooth focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70";

const segmentOnClass =
  "bg-card font-semibold text-ink shadow-[var(--viewer-shadow-card)]";

const segmentOffClass = "text-body hover:text-ink";

/**
 * File-tree row. Not a Button. Selected item rises as a crisp card surface.
 */
export const treeRowClass =
  "flex w-full items-center text-left h-7 pr-2 text-sm rounded-[5px] transition-colors duration-150 ease-smooth focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70";

export const treeRowIdleClass = "text-body hover:bg-ink/[0.045] hover:text-ink";

export const treeRowOnClass =
  "bg-card font-medium text-ink shadow-[var(--viewer-shadow-card)] ring-1 ring-inset ring-hairline";

/** Static meta label (context, price, builtin, effort). Compact archival tag. */
export const metaChipClass =
  "inline-flex max-w-full items-center truncate whitespace-nowrap rounded-[4px] border border-hairline bg-canvas-soft px-1.5 py-0.5 font-mono text-[11px] leading-4 text-mute";

const hairlineField =
  "border border-hairline bg-card/85 text-ink hover:border-hairline-strong hover:bg-card motion-safe:hover:-translate-y-0.5 hover:shadow-[var(--viewer-shadow-pop)]";

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-[5px] text-[13.5px] font-medium squish focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-link/70 disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default:
          "border border-transparent bg-cta text-on-cta hover:bg-cta-deep font-semibold motion-safe:hover:-translate-y-0.5 shadow-[var(--viewer-shadow-card)] hover:shadow-[var(--viewer-shadow-pop)]",
        secondary: hairlineField,
        ghost: `border border-transparent ${quietHoverClass}`,
        outline: hairlineField,
        danger:
          "border border-transparent bg-error text-on-accent hover:bg-error/90 font-semibold motion-safe:hover:-translate-y-0.5 shadow-[var(--viewer-shadow-card)] hover:shadow-[var(--viewer-shadow-pop)]",
        dangerOutline:
          "border border-hairline bg-card text-ink hover:border-error/40 hover:bg-error-soft hover:text-error",
      },
      size: {
        default: "h-9 px-4",
        sm: "h-8 px-3 text-[13px]",
        icon: "h-8 w-8",
        /** On a text line (trajectory step head). 20px box, 4px radius so it stays a button. */
        iconSm: "h-5 w-5 rounded-[4px]",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";

/** Single-choice or multi-choice items inside one hairline box. */
export function SegmentedControl<T extends string>({
  label,
  items,
  selected,
  onSelect,
  className,
  itemClassName,
}: {
  label: string;
  items: readonly { id: T; label: string }[];
  selected: (id: T) => boolean;
  onSelect: (id: T) => void;
  className?: string;
  itemClassName?: string;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className={cn(segmentGroupClass, className)}
    >
      {items.map((item) => {
        const on = selected(item.id);
        return (
          <button
            key={item.id}
            type="button"
            aria-pressed={on}
            onClick={() => onSelect(item.id)}
            className={cn(
              segmentItemClass,
              on ? segmentOnClass : segmentOffClass,
              itemClassName,
            )}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
