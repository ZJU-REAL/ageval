import * as React from "react";

import { cn } from "@ageval/shared/lib/utils";

export function Table({
  className,
  wrapClassName,
  ...props
}: React.HTMLAttributes<HTMLTableElement> & { wrapClassName?: string }) {
  return (
    <div className={cn("relative w-full overflow-auto", wrapClassName)}>
      <table
        className={cn("w-full table-fixed caption-bottom text-sm", className)}
        {...props}
      />
    </div>
  );
}

export function TableHeader({
  className,
  ...props
}: React.HTMLAttributes<HTMLTableSectionElement>) {
  return (
    <thead
      className={cn(
        "bg-thead [&_tr]:border-b [&_tr]:border-dashed [&_tr]:border-hairline-strong [&_tr]:bg-thead [&_tr]:hover:bg-thead [&_th]:border-b [&_th]:border-dashed [&_th]:border-hairline-strong",
        className,
      )}
      {...props}
    />
  );
}

export function TableBody({
  className,
  ...props
}: React.HTMLAttributes<HTMLTableSectionElement>) {
  return (
    <tbody
      className={cn(
        "[&_tr:last-child]:border-0 [&_tr:last-child_td]:border-b-0",
        className,
      )}
      {...props}
    />
  );
}

export function TableRow({
  className,
  ...props
}: React.HTMLAttributes<HTMLTableRowElement>) {
  return (
    <tr
      className={cn(
        "border-b border-hairline-soft [&_td]:border-b [&_td]:border-hairline-soft transition-colors duration-150 hover:bg-row-hover data-[state=selected]:bg-canvas-soft",
        className,
      )}
      {...props}
    />
  );
}

export function TableHead({
  className,
  ...props
}: React.ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      className={cn(
        "h-9 bg-thead px-4 text-left align-middle text-[12.5px] font-medium text-mute whitespace-nowrap overflow-hidden text-ellipsis first:rounded-tl-[6px] last:rounded-tr-[6px]",
        className,
      )}
      {...props}
    />
  );
}

export function TableCell({
  className,
  ...props
}: React.TdHTMLAttributes<HTMLTableCellElement>) {
  return (
    <td
      className={cn(
        "px-4 py-2.5 align-middle text-[13.5px] text-ink whitespace-nowrap overflow-hidden text-ellipsis",
        className,
      )}
      {...props}
    />
  );
}
