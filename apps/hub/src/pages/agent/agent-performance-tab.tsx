import { useMemo } from "react";
import { Link, useNavigate } from "react-router-dom";

import { suiteDetailPath } from "@/components/suite-inspector";
import {
  comparePerformances,
  groupAgentPerformances,
  performanceColumnValue,
} from "@/lib/agent-performances";
import { encodeDatasetId, type AgentPerformance } from "@/lib/api";
import { modelCatalogHref } from "@/lib/links";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { ScoreBar, ScoreRing } from "@ageval/shared/components/score-ring";
import {
  sortRows,
  useTableSort,
} from "@ageval/shared/components/sortable-head";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { formatScore } from "@ageval/shared/lib/utils";

export function AgentPerformanceTab({
  agentId,
  builtin,
  selectedModel,
  performances,
}: {
  agentId: string;
  builtin: boolean;
  selectedModel: string;
  performances: AgentPerformance[];
}) {
  const navigate = useNavigate();
  const visiblePerformances = useMemo(() => {
    if (!selectedModel) return performances;
    return performances.filter(
      (row) => (row.model || "").trim() === selectedModel,
    );
  }, [performances, selectedModel]);

  const performanceGroups = useMemo(
    () =>
      groupAgentPerformances(visiblePerformances, {
        builtin,
        selectedModel,
      }),
    [visiblePerformances, builtin, selectedModel],
  );
  const performanceSort = useTableSort("pass_rate", "desc");
  const sortedPerformanceGroups = useMemo(
    () =>
      performanceGroups.map((group) => ({
        ...group,
        rows: sortRows(
          group.rows,
          performanceSort.sortKey,
          performanceSort.sortDir,
          performanceColumnValue,
          comparePerformances,
        ),
      })),
    [performanceGroups, performanceSort.sortKey, performanceSort.sortDir],
  );

  function openPerformance(row: AgentPerformance) {
    if (!row.dataset_id || !row.suite_run_id) return;
    navigate(
      suiteDetailPath(row.dataset_id, row.suite_run_id, {
        agent: agentId,
        role: row.role,
      }),
    );
  }

  return (
    <section className="space-y-3">
      <p className="text-xs text-mute">
        {builtin
          ? "Leaderboard suites collected onto this card (official plaza by default; a Maintainer can change the range). Observational metrics only; PASS stays on the independent evaluator."
          : "Official public complete release-bound suites with this Agent org's consent (direct attach or an approved Performance request). Observational metrics only; PASS stays on the independent evaluator."}
        {sortedPerformanceGroups.length > 0 ? " · click headers to sort" : null}
      </p>
      {sortedPerformanceGroups.length === 0 ? (
        <p className="text-sm text-mute">
          {selectedModel ? (
            builtin ? (
              "No collected Performance for this model yet."
            ) : (
              "No consented Performance for this model yet."
            )
          ) : builtin ? (
            "No collected Performance yet. Upload a public complete suite on an official Dataset that ran this harness, or attach with Maintainer approval."
          ) : (
            <>
              No Hub Performance yet. Attach a published{" "}
              <span>org/name@version</span> as this Agent&apos;s org owner, or
              approve a Performance request.
            </>
          )}
        </p>
      ) : (
        sortedPerformanceGroups.map((group) => (
          <div key={group.key} className="space-y-2">
            {group.heading ? (
              <h3 className="text-xs text-mute">{group.heading}</h3>
            ) : null}
            <div className="blob-panel overflow-hidden">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>
                      {performanceSort.head("dataset_id", "Dataset")}
                    </TableHead>
                    <TableHead>
                      {performanceSort.head("role", "Role")}
                    </TableHead>
                    <TableHead>
                      {performanceSort.head("model", "Model")}
                    </TableHead>
                    <TableHead>
                      {performanceSort.head("pass_rate", "Pass rate")}
                    </TableHead>
                    <TableHead>
                      {performanceSort.head("mean_score", "Mean score")}
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {group.rows.map((row) => (
                    <TableRow
                      key={`${row.suite_run_id}:${row.role}`}
                      className="cursor-pointer"
                      onClick={() => openPerformance(row)}
                    >
                      <TableCell>
                        <Link
                          to={`/datasets/${encodeDatasetId(row.dataset_id)}?tab=leaderboard`}
                          className={INTERNAL_LINK_CLASS}
                          onClick={(event) => event.stopPropagation()}
                        >
                          {row.dataset_id}
                        </Link>
                      </TableCell>
                      <TableCell>{row.role}</TableCell>
                      <TableCell className="max-w-[12rem] overflow-hidden">
                        <ModelLabel
                          value={row.model}
                          empty="-"
                          to={modelCatalogHref(row.model)}
                        />
                      </TableCell>
                      <TableCell className="tabular-nums">
                        <ScoreRing value={row.pass_rate}>
                          {formatScore(row.pass_rate)}
                        </ScoreRing>
                      </TableCell>
                      <TableCell className="tabular-nums">
                        <ScoreBar value={row.mean_score}>
                          {formatScore(row.mean_score)}
                        </ScoreBar>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
        ))
      )}
    </section>
  );
}
