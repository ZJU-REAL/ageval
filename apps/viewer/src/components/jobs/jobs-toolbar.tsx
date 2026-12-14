import { Search, Trash2 } from "lucide-react";

import { BoardChartControls } from "@ageval/shared/components/board-chart-controls";
import { WaffleLegend } from "@ageval/shared/components/leaderboard-waffle";
import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { formatModelLabel } from "@ageval/shared/lib/utils";

import { StickyChrome } from "@/components/sticky-chrome";
import type { DatasetItem } from "@/lib/api";
import {
  JOB_OPTIONAL_COLUMNS,
  type BoardChartMode,
  type JobColumnId,
  type JobFilterOptions,
  type JobKindFilter,
  type ParetoAxis,
} from "@/lib/jobs-query";

export function JobsToolbar({
  datasets,
  datasetKey,
  duplicateLabels,
  onDatasetChange,
  query,
  onQueryChange,
  kind,
  source,
  agent,
  model,
  filterOptions,
  boardChart,
  paretoAxis,
  suiteChart,
  columnPickerValue,
  onColumnsChange,
  writeParam,
  suiteFinished,
  filteredCount,
  selectedCount,
  indexing,
  onDeleteSelected,
}: {
  datasets: DatasetItem[];
  datasetKey: string;
  duplicateLabels: Set<string>;
  onDatasetChange: (nextDatasetKey: string) => void;
  query: string;
  onQueryChange: (next: string) => void;
  kind: JobKindFilter;
  source: string;
  agent: string;
  model: string;
  filterOptions: JobFilterOptions;
  boardChart: BoardChartMode;
  paretoAxis: ParetoAxis;
  suiteChart: boolean;
  columnPickerValue: JobColumnId[];
  onColumnsChange: (next: JobColumnId[]) => void;
  writeParam: (
    key: string,
    value: string,
    fallback: string,
    extra?: (next: URLSearchParams) => void,
  ) => void;
  suiteFinished: number;
  filteredCount: number;
  selectedCount: number;
  indexing: boolean;
  onDeleteSelected: () => void;
}) {
  return (
    <StickyChrome>
      <div className="flex h-10 items-center gap-2">
        <div className="relative h-10 min-w-0 w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-mute" />
          <Input
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder="Search for jobs..."
            className="pl-9 h-10 focus-visible:border-hairline"
            aria-label="Search jobs"
          />
        </div>
        {suiteChart ? null : (
          <TableColumnPicker
            options={JOB_OPTIONAL_COLUMNS}
            value={columnPickerValue}
            onChange={onColumnsChange}
            ariaLabel="Optional job columns"
          />
        )}
      </div>

      <div className="flex flex-wrap gap-2 items-center">
        {datasets.length > 0 ? (
          <Select value={datasetKey || undefined} onValueChange={onDatasetChange}>
            <SelectTrigger aria-label="Dataset" className="h-10">
              <SelectValue placeholder="Dataset" />
            </SelectTrigger>
            <SelectContent>
              {datasets.map((item) => (
                <SelectItem
                  key={item.key}
                  value={item.key}
                  mono={false}
                  trailing={duplicateLabels.has(item.label) ? item.key : undefined}
                >
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
        <Select
          value={kind}
          onValueChange={(next) => {
            writeParam("kind", next, "all", (nextParams) => {
              if (next === "suite") nextParams.delete("source");
            });
          }}
        >
          <SelectTrigger aria-label="Filter kind" className="h-10">
            <SelectValue placeholder="All kinds" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All kinds</SelectItem>
            {filterOptions.kindOptions.map((k) => (
              <SelectItem key={k} value={k}>
                {k === "single" ? "single" : "suite"}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {filterOptions.showSourceFilter ? (
          <Select value={source} onValueChange={(next) => writeParam("source", next, "all")}>
            <SelectTrigger aria-label="Filter source" className="h-10">
              <SelectValue placeholder="All sources" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All sources</SelectItem>
              {filterOptions.sourceOptions.map((s) => (
                <SelectItem key={s} value={s}>
                  {s}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
        <Select value={agent} onValueChange={(next) => writeParam("agent", next, "all")}>
          <SelectTrigger aria-label="Filter harnesses" className="h-10">
            <SelectValue placeholder="All harnesses" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All harnesses</SelectItem>
            {filterOptions.agentOptions.map((a) => (
              <SelectItem key={a} value={a}>
                {a}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={model} onValueChange={(next) => writeParam("model", next, "all")}>
          <SelectTrigger aria-label="Filter models" className="h-10">
            <SelectValue placeholder="All models" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All models</SelectItem>
            {filterOptions.modelOptions.map((m) => (
              <SelectItem key={m} value={m}>
                {formatModelLabel(m).text}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <div className="flex-1" />
        {indexing ? (
          <span className="text-xs text-mute" role="status" aria-live="polite">
            Indexing usage...
          </span>
        ) : null}
        {kind === "suite" ? (
          <BoardChartControls
            chart={boardChart}
            axis={paretoAxis}
            onChart={(next) =>
              writeParam("chart", next, "table", (nextParams) => {
                if (next !== "pareto") nextParams.delete("axis");
              })
            }
            onAxis={(next) => writeParam("axis", next, "cost")}
            triggerClassName="h-10"
          />
        ) : null}
        {kind === "suite" ? (
          <span
            className="text-sm tabular-nums text-body"
            aria-label={`${suiteFinished} of ${filteredCount} jobs finished`}
          >
            {suiteFinished}/{filteredCount}
            <span className="ml-1 text-mute">finished</span>
          </span>
        ) : selectedCount === 0 ? (
          <span className="text-xs text-mute">
            {filteredCount} job{filteredCount === 1 ? "" : "s"}
          </span>
        ) : null}
        {selectedCount > 0 ? (
          <Button
            type="button"
            variant="dangerOutline"
            size="sm"
            onClick={onDeleteSelected}
          >
            <Trash2 className="h-3.5 w-3.5" />
            Delete {selectedCount}
          </Button>
        ) : null}
      </div>
      {suiteChart ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-mute">
          <span>
            {boardChart === "waffle"
              ? "Each square is one trial. Click a square to open that trial. Observational, not PASS."
              : "Pass rate versus suite cost, tokens, or time. Observational, not PASS."}
          </span>
          {boardChart === "waffle" ? <WaffleLegend /> : null}
        </div>
      ) : null}
    </StickyChrome>
  );
}
