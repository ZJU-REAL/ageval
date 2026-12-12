import { GitBranch, MapPin, SlidersHorizontal } from "lucide-react";

import { HoverTip } from "@ageval/shared/components/hover-tip";
import { metaChipClass } from "@ageval/shared/components/ui/button";
import type { TrialReplay } from "@ageval/shared/lib/trial-types";
import { cn } from "@ageval/shared/lib/utils";

export type ReplayMarkData = Partial<Omit<TrialReplay, "parent_attempt_id">> & {
  parent_attempt_id?: string | null;
};

function divergenceLabel(replay: ReplayMarkData): string {
  const point = replay.first_divergence;
  const field = (point?.field || replay.field || "").trim();
  const ordinal = point?.ordinal ?? replay.ordinal;
  const artifact = (point?.artifact_id || replay.artifact_id || "").trim();
  const server = (point?.server || "").trim();
  const tool = (point?.tool_name || "").trim();
  const path = (point?.path || "").trim();
  if (!field) return "none";
  const target = server && tool ? `${server}/${tool}` : tool || artifact;
  const head = ordinal != null ? `#${ordinal} ${field}` : field;
  const parts = [head];
  if (target) parts.push(target);
  if (path) parts.push(path);
  return parts.join(" · ");
}

function comparatorLabel(replay: ReplayMarkData): string | null {
  const comp = replay.comparator?.trim();
  if (!comp) return null;
  const rawIgnore = replay.comparator_options?.ignore_fields;
  const ignores = Array.isArray(rawIgnore)
    ? rawIgnore.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
    : [];
  if (ignores.length === 0) return comp;
  return `${comp} (ignore: ${ignores.join(", ")})`;
}

export function ReplayMark({
  replay,
  className,
}: {
  replay?: ReplayMarkData | null;
  className?: string;
}) {
  if (!replay) return null;
  const parent = replay.parent_attempt_id?.trim();
  if (!parent) return null;
  const status = replay.status?.trim() || "replay";
  const compText = comparatorLabel(replay);
  const diffSummary =
    replay.first_divergence?.diff_summary?.trim() || replay.state_diff_summary?.trim() || "";
  const chipLabel =
    status === "diverged" ? "replay diverged" : status === "error" ? "replay error" : "replay";
  return (
    <HoverTip
      content={
        <div className="space-y-2 max-w-[36ch]">
          <div className="flex items-start gap-2">
            <GitBranch className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mute" aria-hidden />
            <div className="min-w-0">
              <div className="text-[11px] leading-4 text-mute">Source attempt</div>
              <div className="font-mono text-sm leading-5 text-ink break-all">{parent}</div>
            </div>
          </div>
          {compText ? (
            <div className="flex items-start gap-2">
              <SlidersHorizontal className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mute" aria-hidden />
              <div className="min-w-0">
                <div className="text-[11px] leading-4 text-mute">Comparator</div>
                <div className="font-mono text-xs leading-5 text-body break-words">{compText}</div>
              </div>
            </div>
          ) : null}
          <div className="flex items-start gap-2">
            <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mute" aria-hidden />
            <div className="min-w-0">
              <div className="text-[11px] leading-4 text-mute">Divergence</div>
              <div className="text-sm leading-5 text-ink break-words">{divergenceLabel(replay)}</div>
              {diffSummary ? (
                <div className="mt-0.5 font-mono text-[11px] leading-4 text-mute break-words">
                  {diffSummary}
                </div>
              ) : null}
            </div>
          </div>
        </div>
      }
    >
      <span className={cn(metaChipClass, "shrink-0 cursor-help", className)}>{chipLabel}</span>
    </HoverTip>
  );
}
