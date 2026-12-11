import { useEffect, useMemo } from "react";
import { LayoutGrid } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";
import { cn } from "@ageval/shared/lib/utils";

import {
  KIND_FILTERS,
  STEP_TONE,
  classifyStep,
  isBatchAutoApprovePermission,
  type StepMajor,
  type TrajectoryKind,
} from "./step-utils";

export function TrajectoryKindFilter({
  steps,
  value,
  onChange,
}: {
  steps: TrajectoryStep[];
  value: TrajectoryKind;
  onChange: (next: TrajectoryKind) => void;
}) {
  const items = useMemo(() => {
    const found = new Set<StepMajor>();
    for (const step of steps) {
      if (isBatchAutoApprovePermission(step)) continue;
      found.add(classifyStep(step).major);
    }
    if (found.size < 2) return [];
    return [
      {
        id: "all" as const,
        label: "All",
        icon: LayoutGrid,
      },
      ...KIND_FILTERS.filter((item) => found.has(item.id)),
    ];
  }, [steps]);

  useEffect(() => {
    if (value !== "all" && !items.some((item) => item.id === value)) {
      onChange("all");
    }
  }, [items, onChange, value]);

  if (items.length === 0) return null;
  const selected = items.some((item) => item.id === value) ? value : "all";
  const current = items.find((item) => item.id === selected) ?? items[0];
  const CurrentIcon = current.icon;
  const tone = selected === "all" ? "text-mute" : STEP_TONE[selected];

  return (
    <div className="ml-auto shrink-0">
      <Select
        value={selected}
        onValueChange={(next) => {
          if (items.some((item) => item.id === next)) {
            onChange(next as TrajectoryKind);
          }
        }}
      >
        <SelectTrigger
          aria-label="Trajectory steps"
          className="h-9 w-auto min-w-[8.5rem]"
        >
          <span className="inline-flex items-center gap-2">
            <CurrentIcon className={cn("size-3.5", tone)} aria-hidden />
            <SelectValue />
          </span>
        </SelectTrigger>
        <SelectContent className="w-max min-w-[var(--radix-select-trigger-width)]">
          {items.map((item) => {
            const Icon = item.icon;
            const itemTone =
              item.id === "all" ? "text-mute" : STEP_TONE[item.id];
            return (
              <SelectItem
                key={item.id}
                value={item.id}
                mono={false}
                leading={
                  <Icon className={cn("size-3.5", itemTone)} aria-hidden />
                }
              >
                {item.label}
              </SelectItem>
            );
          })}
        </SelectContent>
      </Select>
    </div>
  );
}
