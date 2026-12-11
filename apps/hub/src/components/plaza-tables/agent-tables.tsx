import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { DatasetOrgHead } from "@/components/dataset-org-tables";
import {
  GroupOutlineRail,
  groupSectionId,
} from "@/components/group-outline";
import {
  GroupedTables,
  type GroupedTableGroup,
} from "@/components/grouped-tables";
import { suiteDetailPath } from "@/components/suite-inspector";
import { comparePerformances } from "@/lib/agent-performances";
import {
  encodeDatasetId,
  latestPackageByDataset,
  splitPackageId,
  type AgentPerformance,
  type OrgRow,
  type PackageRelease,
} from "@/lib/api";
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
import { resolveEntityMark } from "@ageval/shared/lib/brand-marks";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";

import {
  PLAZA_CHROME_ID,
  PLAZA_PIN_SLOT_ID,
  PassMeanCells,
  STICKY_TH,
  orgNameOf,
  sortOrgIds,
  usePlazaSort,
} from "./shared";

const plazaAgentSectionId = groupSectionId("plaza-agent");

function isBuiltinAgentId(packageId: string): boolean {
  return !packageId.includes("/");
}

function agentHref(packageId: string): string {
  return `/agents/${encodeDatasetId(packageId)}?tab=performance`;
}

export function PlazaAgentTables({
  rows,
  agents,
  orgs,
}: {
  rows: AgentPerformance[];
  agents: PackageRelease[];
  orgs: Map<string, OrgRow>;
}) {
  const navigate = useNavigate();
  const { sortKey, sortDir, head } = usePlazaSort();
  const [pinned, setPinned] = useState<string | null>(null);
  const packs = useMemo(() => {
    const map = new Map<string, PackageRelease>();
    for (const row of latestPackageByDataset(agents)) {
      map.set(row.dataset_id, row);
    }
    return map;
  }, [agents]);

  function sortValue(row: AgentPerformance, key: string): unknown {
    if (key === "agent") return row.package_id || "";
    if (key === "dataset_id") return row.dataset_id || "";
    if (key === "role") return row.role || "";
    if (key === "model") return row.model || "";
    if (key === "pass_rate") return row.pass_rate ?? null;
    if (key === "mean_score") return row.mean_score ?? null;
    return null;
  }

  const byOrg = new Map<string, AgentPerformance[]>();
  for (const row of rows) {
    const pid = row.package_id || "";
    const org = isBuiltinAgentId(pid)
      ? "_builtin"
      : packs.get(pid)?.org_id || splitPackageId(pid).org || "";
    const list = byOrg.get(org) ?? [];
    list.push(row);
    byOrg.set(org, list);
  }
  const orgIds = sortOrgIds([...byOrg.keys()], orgs, (orgId) => {
    if (orgId === "_builtin") return false;
    return (
      orgs.get(orgId)?.official ||
      (byOrg.get(orgId) ?? []).some((row) => packs.get(row.package_id)?.official) ||
      false
    );
  });

  const groups: GroupedTableGroup[] = orgIds.map((orgId) => {
    const items = sortRows(
      byOrg.get(orgId) || [],
      sortKey,
      sortDir,
      sortValue,
      comparePerformances,
    );
    const builtin = orgId === "_builtin";
    const name = builtin
      ? "Builtin"
      : orgId
        ? orgNameOf(orgId, orgs)
        : "Unmatched";
    const info = !builtin && orgId ? orgs.get(orgId) : undefined;
    const official =
      !builtin &&
      (info?.official ||
        items.some((row) => packs.get(row.package_id)?.official) ||
        false);
    return {
      id: orgId || "unmatched",
      count: items.length,
      head: (count: number) =>
        builtin ? (
          <div className="flex items-center gap-2">
            <h3 className="text-base font-semibold text-ink">Builtin</h3>
            <span className="ml-auto text-xs text-mute tabular-nums">
              {count}
            </span>
          </div>
        ) : (
          <DatasetOrgHead
            orgId={orgId}
            name={name}
            info={info}
            official={official}
            count={count}
          />
        ),
      columns: (
        <>
          <TableHead className={STICKY_TH}>{head("agent", "Agent")}</TableHead>
          <TableHead className={STICKY_TH}>
            {head("dataset_id", "Dataset")}
          </TableHead>
          <TableHead className={STICKY_TH}>{head("role", "Role")}</TableHead>
          <TableHead className={STICKY_TH}>{head("model", "Model")}</TableHead>
          <TableHead className={STICKY_TH}>
            {head("pass_rate", "Pass rate")}
          </TableHead>
          <TableHead className={STICKY_TH}>
            {head("mean_score", "Mean score")}
          </TableHead>
        </>
      ),
      body: (
        <TableBody>
          {items.map((row) => (
            <TableRow
              key={`${row.suite_run_id}:${row.role}:${row.package_id}`}
              className="cursor-pointer"
              onClick={() =>
                navigate(
                  suiteDetailPath(row.dataset_id, row.suite_run_id, {
                    agent: row.package_id,
                    role: row.role,
                  }),
                )
              }
              role="link"
              aria-label="Open suite run"
            >
              <TableCell className="max-w-[12rem] overflow-hidden">
                <HarnessLabel
                  value={row.package_id}
                  to={agentHref(row.package_id)}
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
              <TableCell>{row.role}</TableCell>
              <TableCell className="max-w-[12rem] overflow-hidden">
                <ModelLabel value={row.model} empty="-" />
              </TableCell>
              <PassMeanCells
                passRate={row.pass_rate}
                meanScore={row.mean_score}
              />
            </TableRow>
          ))}
        </TableBody>
      ),
    };
  });

  const outlineItems = orgIds.map((orgId) => {
    const builtin = orgId === "_builtin";
    const name = builtin
      ? "Builtin"
      : orgId
        ? orgNameOf(orgId, orgs)
        : "Unmatched";
    const info = !builtin && orgId ? orgs.get(orgId) : undefined;
    const mark = builtin
      ? null
      : resolveEntityMark({
          iconKey: info?.icon_key,
          iconGithub: info?.icon_github,
          displayName: name,
        });
    return {
      id: orgId || "unmatched",
      name,
      count: (byOrg.get(orgId) || []).length,
      mark: mark ? (
        <BrandMark mark={mark} size={16} className="shrink-0" title={name} />
      ) : null,
    };
  });

  return (
    <GroupOutlineRail
      items={outlineItems}
      activeId={pinned}
      label="Organizations"
      chromeId={PLAZA_CHROME_ID}
      sectionId={plazaAgentSectionId}
      stickVar="--leaderboard-stick-top"
    >
      <GroupedTables
        chromeId={PLAZA_CHROME_ID}
        pinSlotId={PLAZA_PIN_SLOT_ID}
        groups={groups}
        sectionId={plazaAgentSectionId}
        onPinned={setPinned}
      />
    </GroupOutlineRail>
  );
}
