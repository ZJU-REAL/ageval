import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { Outcome } from "@ageval/shared/components/trial/outcome";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";

import {
  errorCodeRows,
  formatCount,
  formatRate,
  gapCaption,
  repeatedCalls,
} from "./analysis-helpers";

export function StatsBody({ metrics }: { metrics: Record<string, unknown> }) {
  const calls = repeatedCalls(metrics);
  const codes = errorCodeRows(metrics);
  const gaps = gapCaption(metrics);
  const showArgs = calls.some((row) => row.args);
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5">
        <Stat label="Invokes" value={formatCount(metrics.invoke_count)} />
        <Stat label="Tool calls" value={formatCount(metrics.tool_call_count)} />
        <Stat label="Tool failures" value={formatCount(metrics.tool_failure_count)} />
        <Stat label="Failure rate" value={formatRate(metrics.tool_failure_rate)} />
        <Stat label="Upstream stalls" value={formatCount(metrics.upstream_stall_count)} />
      </div>
      {calls.length > 0 ? (
        <CountTable
          label="Repeated tool calls"
          columns={
            showArgs
              ? [
                  { id: "tool", label: "Tool", kind: "text" },
                  { id: "arguments", label: "Arguments", kind: "text" },
                  { id: "repeats", label: "Repeats", kind: "count" },
                ]
              : [
                  { id: "tool", label: "Tool", kind: "text" },
                  { id: "repeats", label: "Repeats", kind: "count" },
                ]
          }
          rows={calls.map((row, index) => ({
            key: `${row.name}-${index}`,
            cells: {
              tool: row.name,
              arguments: row.args || "-",
              repeats: String(row.count),
            },
          }))}
        />
      ) : null}
      {codes.length > 0 ? (
        <CountTable
          label="Error codes"
          columns={[
            { id: "code", label: "Code", kind: "text" },
            { id: "count", label: "Count", kind: "count" },
          ]}
          rows={codes.map((row, index) => ({
            key: `${row.code}-${index}`,
            cells: { code: row.code, count: String(row.count) },
          }))}
        />
      ) : null}
      {gaps ? <p className="text-xs text-mute">{gaps}</p> : null}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <Outcome label={label}>
      <span className="font-mono tabular-nums">{value}</span>
    </Outcome>
  );
}

function CountTable({
  label,
  columns,
  rows,
}: {
  label: string;
  columns: Array<{ id: string; label: string; kind: "text" | "count" }>;
  rows: Array<{ key: string; cells: Record<string, string> }>;
}) {
  const lead = columns[0]?.id;
  return (
    <div className="-mx-4 space-y-2 border-t border-hairline pt-3">
      <p className="px-4 text-xs text-mute">{label}</p>
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            {columns.map((column) => (
              <TableHead key={column.id}>{column.label}</TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.key}>
              {columns.map((column) =>
                column.kind === "count" ? (
                  <TableCell key={column.id} className="tabular-nums text-body">
                    {row.cells[column.id]}
                  </TableCell>
                ) : (
                  <TableCell
                    key={column.id}
                    className={column.id === lead ? "font-medium" : "text-body"}
                  >
                    <TruncateTip className="block w-full" text={row.cells[column.id] || "-"} />
                  </TableCell>
                ),
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
