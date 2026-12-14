import type { ReactNode } from "react";

export function Outcome({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div>
      <div className="mb-1 font-mono text-[11px] text-mute">{label}</div>
      <div className="figure text-ink">{children}</div>
    </div>
  );
}
