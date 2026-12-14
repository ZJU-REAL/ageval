import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import {
  GroupOutlineRail,
  groupSectionId,
} from "@/components/group-outline";
import {
  GroupedTables,
  type GroupedTableGroup,
} from "@/components/grouped-tables";
import { LabGroupHead } from "@/components/lab-group-head";
import { suiteDetailPath } from "@/components/suite-inspector";
import { agentPackageHref } from "@/lib/agent-models";
import { comparePerformances } from "@/lib/agent-performances";
import {
  encodeDatasetId,
  latestPackageByDataset,
  type AgentPerformance,
  type PackageRelease,
} from "@/lib/api";
import { performanceCanonical } from "@/lib/model-appearances";
import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { LabMark } from "@ageval/shared/components/lab-mark";
import { ScoreRing } from "@ageval/shared/components/score-ring";
import { sortRows } from "@ageval/shared/components/sortable-head";
import {
  TableBody,
  TableCell,
  TableHead,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { loadModelPin } from "@ageval/shared/lib/model-pin";
import { formatScore } from "@ageval/shared/lib/utils";

import {
  PLAZA_CHROME_ID,
  PLAZA_PIN_SLOT_ID,
  STICKY_TH,
  usePlazaSort,
} from "./shared";

type ModelPlazaRow = AgentPerformance & { canonical: string };

export function PlazaModelTables({
  rows,
  agents = [],
}: {
  rows: AgentPerformance[];
  agents?: PackageRelease[];
}) {
  const navigate = useNavigate();
  const { sortKey, sortDir, head } = usePlazaSort();
  const [pinned, setPinned] = useState<string | null>(null);
  const pin = loadModelPin();
  const sectionId = groupSectionId("plaza-model");
  const packs = useMemo(() => {
    const map = new Map<string, PackageRelease>();
    for (const row of latestPackageByDataset(agents)) {
      map.set(row.dataset_id, row);
    }
    return map;
  }, [agents]);

  const joined = useMemo(() => {
    const out: ModelPlazaRow[] = [];
    for (const row of rows) {
      const canonical = performanceCanonical(row);
      if (!canonical) continue;
      out.push({ ...row, canonical });
    }
    return out;
  }, [rows]);

  function sortValue(row: ModelPlazaRow, key: string): unknown {
    if (key === "model") return pin.models[row.canonical]?.name || row.canonical;
    if (key === "harness") return row.package_id || "";
    if (key === "dataset_id") return row.dataset_id || "";
    if (key === "overlay") return row.model || "";
    if (key === "pass_rate") return row.pass_rate ?? null;
    return null;
  }

  const byLab = new Map<string, ModelPlazaRow[]>();
  for (const row of joined) {
    const lab = pin.models[row.canonical]?.lab ?? "";
    const list = byLab.get(lab) ?? [];
    list.push(row);
    byLab.set(lab, list);
  }
  const labs = [...byLab.entries()].sort(([a], [b]) =>
    (pin.labs[a]?.name || a).localeCompare(pin.labs[b]?.name || b),
  );

  const groups: GroupedTableGroup[] = labs.map(([lab, items]) => {
    const sorted = sortRows(
      items,
      sortKey,
      sortDir,
      sortValue,
      comparePerformances,
    );
    const name = pin.labs[lab]?.name || lab || "Unmatched";
    return {
      id: lab || "unmatched",
      count: sorted.length,
      head: (count: number, index?: number) => (
        <LabGroupHead lab={lab} name={name} count={count} index={index} />
      ),
      columns: (
        <>
          <TableHead className={STICKY_TH}>{head("model", "Model")}</TableHead>
          <TableHead className={STICKY_TH}>
            {head("harness", "Harness")}
          </TableHead>
          <TableHead className={STICKY_TH}>
            {head("dataset_id", "Dataset")}
          </TableHead>
          <TableHead className={STICKY_TH}>
            {head("overlay", "Overlay")}
          </TableHead>
          <TableHead className={STICKY_TH}>
            {head("pass_rate", "Pass")}
          </TableHead>
        </>
      ),
      body: (
        <TableBody>
          {sorted.map((row) => {
            const info = pin.models[row.canonical];
            return (
              <TableRow
                key={`${row.canonical}:${row.package_id}:${row.suite_run_id}:${row.role}`}
                className="cursor-pointer"
                onClick={() =>
                  navigate(suiteDetailPath(row.dataset_id, row.suite_run_id))
                }
                role="link"
                aria-label="Open suite run"
              >
                <TableCell>
                  <Link
                    to={`/models/${encodeDatasetId(row.canonical)}?tab=performance`}
                    className={`font-medium ${INTERNAL_LINK_CLASS}`}
                    onClick={(event) => event.stopPropagation()}
                  >
                    {info?.name || row.canonical}
                  </Link>
                  <div className="truncate text-[13px] text-mute">
                    {row.canonical}
                  </div>
                </TableCell>
                <TableCell className="max-w-[12rem] overflow-hidden">
                  <HarnessLabel
                    value={row.package_id}
                    to={agentPackageHref(row.package_id, row.model)}
                    pack={packs.get(row.package_id)}
                    onClick={(event) => event.stopPropagation()}
                  />
                </TableCell>
                <TableCell>
                  <Link
                    to={`/datasets/${encodeDatasetId(row.dataset_id)}?tab=leaderboard`}
                    className={INTERNAL_LINK_CLASS}
                    onClick={(event) => event.stopPropagation()}
                  >
                    {row.dataset_id}
                  </Link>
                </TableCell>
                <TableCell className="text-body">{row.model || "-"}</TableCell>
                <TableCell className="tabular-nums">
                  <ScoreRing value={row.pass_rate}>
                    {formatScore(row.pass_rate)}
                  </ScoreRing>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      ),
    };
  });

  const outlineItems = labs.map(([lab, labRows]) => ({
    id: lab || "unmatched",
    name: pin.labs[lab]?.name || lab || "Unmatched",
    count: labRows.length,
    mark: lab ? <LabMark lab={lab} size={16} className="shrink-0" /> : null,
  }));

  return (
    <GroupOutlineRail
      items={outlineItems}
      activeId={pinned}
      label="Labs"
      chromeId={PLAZA_CHROME_ID}
      sectionId={sectionId}
      stickVar="--leaderboard-stick-top"
    >
      <GroupedTables
        chromeId={PLAZA_CHROME_ID}
        pinSlotId={PLAZA_PIN_SLOT_ID}
        groups={groups}
        sectionId={sectionId}
        onPinned={setPinned}
      />
    </GroupOutlineRail>
  );
}

export function plazaModelRowCount(rows: AgentPerformance[]): number {
  return rows.reduce((n, row) => n + (performanceCanonical(row) ? 1 : 0), 0);
}
