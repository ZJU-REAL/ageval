import { useState } from "react";

import type { OrgRow } from "@/lib/api";
import { ScoreBar, ScoreRing } from "@ageval/shared/components/score-ring";
import {
  SortableHead,
  nextSort,
  type SortDir,
} from "@ageval/shared/components/sortable-head";
import { TableCell } from "@ageval/shared/components/ui/table";
import { formatScore } from "@ageval/shared/lib/utils";

export const PLAZA_CHROME_ID = "leaderboard-chrome";
export const PLAZA_PIN_SLOT_ID = "leaderboard-pin";

export const STICKY_TH =
  "sticky z-10 bg-canvas-soft top-[var(--leaderboard-stick-top,0px)]";

export function defaultScoreCompare(
  a: {
    pass_rate?: number | null;
    mean_score?: number | null;
    created_at?: number | string;
  },
  b: {
    pass_rate?: number | null;
    mean_score?: number | null;
    created_at?: number | string;
  },
): number {
  const pr = (b.pass_rate ?? -1) - (a.pass_rate ?? -1);
  if (pr !== 0) return pr;
  const ms = (b.mean_score ?? -1) - (a.mean_score ?? -1);
  if (ms !== 0) return ms;
  return (Number(b.created_at) || 0) - (Number(a.created_at) || 0);
}

export function usePlazaSort(
  defaultKey = "pass_rate",
  defaultDir: SortDir = "desc",
) {
  const [sortKey, setSortKey] = useState<string | null>(defaultKey);
  const [sortDir, setSortDir] = useState<SortDir>(defaultDir);

  function onSort(key: string) {
    const next = nextSort(sortKey, sortDir, key);
    setSortKey(next.dir ? next.key : null);
    setSortDir(next.dir);
  }

  function head(key: string, label: string) {
    return (
      <SortableHead
        label={label}
        active={sortKey === key}
        dir={sortKey === key ? sortDir : null}
        onClick={() => onSort(key)}
      />
    );
  }

  return { sortKey, sortDir, head };
}

export function orgNameOf(orgId: string, orgs: Map<string, OrgRow>): string {
  return orgs.get(orgId)?.display_name || orgs.get(orgId)?.name || orgId;
}

export function sortOrgIds(
  ids: string[],
  orgs: Map<string, OrgRow>,
  officialOf: (orgId: string) => boolean,
): string[] {
  return [...ids].sort((a, b) => {
    if (a === "_builtin" && b !== "_builtin") return -1;
    if (b === "_builtin" && a !== "_builtin") return 1;
    const byOfficial = (officialOf(a) ? 0 : 1) - (officialOf(b) ? 0 : 1);
    if (byOfficial !== 0) return byOfficial;
    const an = a && a !== "_builtin" ? orgNameOf(a, orgs) : "Builtin";
    const bn = b && b !== "_builtin" ? orgNameOf(b, orgs) : "Builtin";
    return an.localeCompare(bn);
  });
}

export function PassMeanCells({
  passRate,
  meanScore,
  passAsPercent,
}: {
  passRate?: number | null;
  meanScore?: number | null;
  passAsPercent?: boolean;
}) {
  return (
    <>
      <TableCell className="tabular-nums">
        <ScoreRing value={passRate}>
          {passRate == null
            ? "-"
            : passAsPercent
              ? `${(Number(passRate) * 100).toFixed(1)}%`
              : formatScore(passRate)}
        </ScoreRing>
      </TableCell>
      <TableCell className="tabular-nums">
        <ScoreBar value={meanScore}>{formatScore(meanScore)}</ScoreBar>
      </TableCell>
    </>
  );
}
