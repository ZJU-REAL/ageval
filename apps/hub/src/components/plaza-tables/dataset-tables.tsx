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
import { LeaderboardPareto } from "@ageval/shared/components/leaderboard-pareto";
import { LeaderboardWaffle } from "@/components/leaderboard-waffle";
import { OfficialMark } from "@/components/official-mark";
import { suiteDetailPath } from "@/components/suite-inspector";
import { agentPackageHref } from "@/lib/agent-models";
import {
  encodeDatasetId,
  latestPackageByDataset,
  splitPackageId,
  uniqueAgentRefs,
  type PackageRelease,
  type SuiteRow,
} from "@/lib/api";
import type { BoardChart, ParetoAxis } from "@ageval/shared/lib/leaderboard-charts";
import { harnessHref, modelCatalogHref } from "@/lib/links";
import { BrandMark } from "@ageval/shared/components/brand-mark";
import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { sortRows } from "@ageval/shared/components/sortable-head";
import {
  TableBody,
  TableCell,
  TableHead,
  TableRow,
} from "@ageval/shared/components/ui/table";
import {
  markFromPackage,
  resolveEntityMark,
} from "@ageval/shared/lib/brand-marks";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { displayLabelsFromOverlay, formatDate } from "@ageval/shared/lib/utils";

import {
  PLAZA_CHROME_ID,
  PLAZA_PIN_SLOT_ID,
  PassMeanCells,
  STICKY_TH,
  defaultScoreCompare,
  usePlazaSort,
} from "./shared";

const plazaDatasetSectionId = groupSectionId("plaza-dataset");

function datasetLeaf(
  datasetId: string,
  packs: Map<string, PackageRelease>,
): string {
  const row = packs.get(datasetId);
  return row?.display_name?.trim() || splitPackageId(datasetId).name || datasetId;
}

function suiteDatasetId(suite: SuiteRow): string {
  return suite.dataset_id || "";
}

function suiteCreatedAt(suite: SuiteRow): number | null {
  const n = Number(suite.created_at);
  return Number.isFinite(n) && n > 0 ? n : null;
}

function sortDatasetIds(
  ids: string[],
  packs: Map<string, PackageRelease>,
): string[] {
  return [...ids].sort((a, b) => {
    if (!a && b) return 1;
    if (a && !b) return -1;
    const pa = packs.get(a);
    const pb = packs.get(b);
    const byOfficial = (pa?.official ? 0 : 1) - (pb?.official ? 0 : 1);
    if (byOfficial !== 0) return byOfficial;
    const byName = datasetLeaf(a, packs).localeCompare(datasetLeaf(b, packs));
    if (byName !== 0) return byName;
    return a.localeCompare(b);
  });
}

function plazaDatasetName(datasetId: string, pack?: PackageRelease): string {
  return datasetId
    ? pack?.display_name?.trim() || splitPackageId(datasetId).name || datasetId
    : "Unmatched";
}

function plazaDatasetMark(
  datasetId: string,
  pack: PackageRelease | undefined,
  name: string,
) {
  return pack
    ? markFromPackage(pack)
    : resolveEntityMark({ displayName: name, packageId: datasetId || undefined });
}

function PlazaDatasetHead({
  datasetId,
  pack,
  count,
}: {
  datasetId: string;
  pack?: PackageRelease;
  count: number;
}) {
  const name = plazaDatasetName(datasetId, pack);
  const description = pack?.description?.trim() || "";
  const mark = plazaDatasetMark(datasetId, pack, name);
  return (
    <div className="flex items-center gap-2">
      <BrandMark mark={mark} size={22} title={name} />
      <h3 className="text-base font-semibold text-ink">
        {datasetId ? (
          <Link
            to={`/datasets/${encodeDatasetId(datasetId)}?tab=leaderboard`}
            className={`inline-flex items-center gap-1 ${INTERNAL_LINK_CLASS}`}
          >
            {name}
          </Link>
        ) : (
          name
        )}
      </h3>
      {pack?.official ? <OfficialMark kind="dataset" /> : null}
      {description ? (
        <span
          className="hidden min-w-0 flex-1 truncate text-sm text-mute sm:block"
          title={description}
        >
          {description}
        </span>
      ) : null}
      <span className="ml-auto text-xs text-mute tabular-nums">{count}</span>
    </div>
  );
}

function HarnessCells({ suite }: { suite: SuiteRow }) {
  const derived = displayLabelsFromOverlay(suite.job_overlay);
  const agentText = derived.agent || suite.agent_label || "";
  const modelText = derived.model || suite.model_label || "";
  const runtimeLinks = uniqueAgentRefs(suite.agent_refs);
  return (
    <>
      {runtimeLinks.length ? (
        <TableCell className="max-w-[12rem] overflow-hidden">
          <span className="flex min-w-0 flex-col gap-0.5">
            {runtimeLinks.map((ref) => (
              <HarnessLabel
                key={ref.package_id}
                value={ref.package_id}
                to={agentPackageHref(ref.package_id)}
              />
            ))}
          </span>
        </TableCell>
      ) : (
        <TableCell className="max-w-[12rem] overflow-hidden">
          <HarnessLabel value={agentText} to={harnessHref(agentText)} empty="-" />
        </TableCell>
      )}
      <TableCell className="max-w-[12rem] overflow-hidden">
        <ModelLabel value={modelText} to={modelCatalogHref(modelText)} />
      </TableCell>
    </>
  );
}

export function PlazaDatasetTables({
  suites,
  datasets,
  chart = "table",
  axis = "cost",
}: {
  suites: SuiteRow[];
  datasets: PackageRelease[];
  chart?: BoardChart;
  axis?: ParetoAxis;
}) {
  const navigate = useNavigate();
  const { sortKey, sortDir, head } = usePlazaSort();
  const [pinned, setPinned] = useState<string | null>(null);
  const packs = useMemo(() => {
    const map = new Map<string, PackageRelease>();
    for (const row of latestPackageByDataset(datasets)) {
      map.set(row.dataset_id, row);
    }
    return map;
  }, [datasets]);
  const showUploaded = suites.some((row) => suiteCreatedAt(row) != null);

  function sortValue(row: SuiteRow, key: string): unknown {
    if (key === "pass_rate") return row.pass_rate ?? null;
    if (key === "mean_score") return row.mean_score ?? null;
    if (key === "created_at") return suiteCreatedAt(row);
    if (key === "harness") {
      return (
        uniqueAgentRefs(row.agent_refs)
          .map((ref) => ref.package_id)
          .join(" ") ||
        displayLabelsFromOverlay(row.job_overlay).agent ||
        row.agent_label ||
        ""
      );
    }
    if (key === "model") {
      return (
        displayLabelsFromOverlay(row.job_overlay).model || row.model_label || ""
      );
    }
    return null;
  }

  const byDataset = new Map<string, SuiteRow[]>();
  for (const suite of suites) {
    const datasetId = suiteDatasetId(suite);
    const list = byDataset.get(datasetId) ?? [];
    list.push(suite);
    byDataset.set(datasetId, list);
  }
  const datasetIds = sortDatasetIds([...byDataset.keys()], packs);

  const groups: GroupedTableGroup[] = datasetIds.map((datasetId) => {
    const raw = byDataset.get(datasetId) || [];
    const items =
      chart === "table"
        ? sortRows(raw, sortKey, sortDir, sortValue, defaultScoreCompare)
        : raw;
    const pack = packs.get(datasetId);
    const headNode = (count: number) => (
      <PlazaDatasetHead datasetId={datasetId} pack={pack} count={count} />
    );
    const openSuite = (id: string | null) => {
      if (!id) return;
      navigate(suiteDetailPath(datasetId, id));
    };
    if (chart === "waffle") {
      return {
        id: datasetId || "unmatched",
        count: items.length,
        head: headNode,
        body: (
          <LeaderboardWaffle
            suites={items}
            datasetId={datasetId}
            showCaption={false}
            onOpenSuite={openSuite}
          />
        ),
      };
    }
    if (chart === "pareto") {
      return {
        id: datasetId || "unmatched",
        count: items.length,
        head: headNode,
        body: (
          <LeaderboardPareto
            suites={items}
            axis={axis}
            onOpenSuite={openSuite}
          />
        ),
      };
    }
    return {
      id: datasetId || "unmatched",
      count: items.length,
      head: headNode,
      columns: (
        <>
          <TableHead className={STICKY_TH}>
            {head("harness", "Harness")}
          </TableHead>
          <TableHead className={STICKY_TH}>{head("model", "Model")}</TableHead>
          <TableHead className={STICKY_TH}>
            {head("pass_rate", "Pass rate")}
          </TableHead>
          <TableHead className={STICKY_TH}>
            {head("mean_score", "Mean score")}
          </TableHead>
          {showUploaded ? (
            <TableHead className={STICKY_TH}>
              {head("created_at", "Uploaded")}
            </TableHead>
          ) : null}
        </>
      ),
      body: (
        <TableBody>
          {items.map((suite) => (
            <TableRow
              key={suite.suite_run_id}
              className="cursor-pointer"
              onClick={() =>
                navigate(
                  suiteDetailPath(suiteDatasetId(suite), suite.suite_run_id),
                )
              }
              role="link"
              aria-label="Open suite run"
            >
              <HarnessCells suite={suite} />
              <PassMeanCells
                passRate={suite.pass_rate}
                meanScore={suite.mean_score}
                passAsPercent
              />
              {showUploaded ? (
                <TableCell className="whitespace-nowrap text-sm text-mute tabular-nums">
                  {suiteCreatedAt(suite) != null
                    ? formatDate(suite.created_at)
                    : "-"}
                </TableCell>
              ) : null}
            </TableRow>
          ))}
        </TableBody>
      ),
    };
  });

  const outlineItems = datasetIds.map((datasetId) => {
    const pack = packs.get(datasetId);
    const name = plazaDatasetName(datasetId, pack);
    return {
      id: datasetId || "unmatched",
      name,
      count: (byDataset.get(datasetId) || []).length,
      mark: (
        <BrandMark
          mark={plazaDatasetMark(datasetId, pack, name)}
          size={16}
          className="shrink-0"
          title={name}
        />
      ),
    };
  });

  return (
    <GroupOutlineRail
      items={outlineItems}
      activeId={pinned}
      label="Datasets"
      chromeId={PLAZA_CHROME_ID}
      sectionId={plazaDatasetSectionId}
      stickVar="--leaderboard-stick-top"
    >
      <GroupedTables
        chromeId={PLAZA_CHROME_ID}
        pinSlotId={PLAZA_PIN_SLOT_ID}
        groups={groups}
        sectionId={plazaDatasetSectionId}
        onPinned={setPinned}
      />
    </GroupOutlineRail>
  );
}
