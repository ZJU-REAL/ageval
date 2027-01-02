import { useMemo } from "react";

import { BoardChartControls } from "@ageval/shared/components/board-chart-controls";
import { LeaderboardPareto } from "@ageval/shared/components/leaderboard-pareto";
import {
  LEADERBOARD_OPTIONAL_COLUMNS,
  LEADERBOARD_OPTIONAL_DEFAULT,
  LEADERBOARD_OPTIONAL_IDS,
  LeaderboardTable,
} from "@/components/leaderboard-table";
import { LeaderboardWaffle } from "@/components/leaderboard-waffle";
import {
  isDraftRelease,
  versionLabel,
  type PackageRelease,
  type SuiteRow,
} from "@/lib/api";
import { getGithubUser } from "@/lib/auth";
import type { BoardChart, ParetoAxis } from "@ageval/shared/lib/leaderboard-charts";
import { LEADERBOARD_K_FIXTURES } from "@/lib/leaderboard-fixtures";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";
import { formatDay } from "@ageval/shared/lib/utils";

export type BoardView = "public" | "internal";

/** Sentinel for the Leaderboard version Select (omit `?dataset_version=`). */
export const ALL_BOARD_VERSIONS = "all";

function suiteDatasetVersion(suite: SuiteRow): string {
  return (suite.dataset_version || "").trim();
}

function filterSuitesByDatasetVersion(
  suites: SuiteRow[],
  version: string | null,
): SuiteRow[] {
  if (!version) return suites;
  return suites.filter((row) => suiteDatasetVersion(row) === version);
}

function boardVersionLabel(
  version: string,
  releases: PackageRelease[],
): string {
  const hit = releases.find((row) => row.version === version);
  if (hit) return versionLabel(hit);
  return version === "draft" ? "draft" : `v${version}`;
}

function compareBoardVersions(
  a: string,
  aRelease: PackageRelease | null,
  b: string,
  bRelease: PackageRelease | null,
): number {
  const aDraft = aRelease
    ? isDraftRelease(aRelease)
      ? 1
      : 0
    : a === "draft"
      ? 1
      : 0;
  const bDraft = bRelease
    ? isDraftRelease(bRelease)
      ? 1
      : 0
    : b === "draft"
      ? 1
      : 0;
  if (aDraft !== bDraft) return bDraft - aDraft;
  const byDate = (bRelease?.created_at ?? 0) - (aRelease?.created_at ?? 0);
  if (byDate !== 0) return byDate;
  return b.localeCompare(a, undefined, { numeric: true });
}

function isRankedBoundKind(kind: string | undefined): boolean {
  return kind === "release" || kind === "source";
}

function isInternalSuite(suite: SuiteRow): boolean {
  return suite.complete !== true || !isRankedBoundKind(suite.bound_kind);
}

export function DatasetLeaderboardTab({
  datasetId,
  versions,
  jobSuites,
  boardSuites,
  boardView,
  boardVersion,
  boardChart,
  paretoAxis,
  demoLeaderboard,
  onBoardViewChange,
  onBoardVersionChange,
  onBoardChartChange,
  onParetoAxisChange,
  onOpenSuite,
}: {
  datasetId: string;
  versions: PackageRelease[];
  jobSuites: SuiteRow[];
  boardSuites: SuiteRow[];
  boardView: BoardView;
  boardVersion: string | null;
  boardChart: BoardChart;
  paretoAxis: ParetoAxis;
  demoLeaderboard: boolean;
  onBoardViewChange: (next: BoardView) => void;
  onBoardVersionChange: (next: string) => void;
  onBoardChartChange: (next: BoardChart) => void;
  onParetoAxisChange: (next: ParetoAxis) => void;
  onOpenSuite: (id: string | null) => void;
}) {
  const [leaderboardColumns, setLeaderboardColumns] = useTableColumns(
    "ageval.hub.columns.leaderboard",
    LEADERBOARD_OPTIONAL_IDS,
    LEADERBOARD_OPTIONAL_DEFAULT,
  );

  const internalSuites = useMemo(
    () => jobSuites.filter(isInternalSuite),
    [jobSuites],
  );
  const login = (getGithubUser() || "").toLowerCase();
  const awaitingListingVisible = useMemo(() => {
    const awaiting = jobSuites.filter(
      (row) =>
        Boolean(row.complete) &&
        isRankedBoundKind(row.bound_kind) &&
        !row.board_listed &&
        (row.uploaded_by || "").toLowerCase() === login,
    );
    return awaiting.filter(
      (row) =>
        !boardSuites.some((listed) => listed.suite_run_id === row.suite_run_id),
    );
  }, [jobSuites, boardSuites, login]);

  const boardVersionOptions = useMemo(() => {
    const byVersion = new Map<string, PackageRelease | null>();
    for (const row of versions) {
      if (row.version) byVersion.set(row.version, row);
    }
    const suitePool = demoLeaderboard
      ? LEADERBOARD_K_FIXTURES
      : [...jobSuites, ...boardSuites];
    for (const row of suitePool) {
      const v = suiteDatasetVersion(row);
      if (v && !byVersion.has(v)) byVersion.set(v, null);
    }
    if (boardVersion && !byVersion.has(boardVersion)) {
      byVersion.set(boardVersion, null);
    }
    return [...byVersion.entries()].sort(([a, ra], [b, rb]) =>
      compareBoardVersions(a, ra, b, rb),
    );
  }, [versions, jobSuites, boardSuites, boardVersion, demoLeaderboard]);

  const activeSuites = useMemo(() => {
    const source = demoLeaderboard
      ? LEADERBOARD_K_FIXTURES
      : boardView === "internal"
        ? internalSuites
        : boardSuites;
    return filterSuitesByDatasetVersion(source, boardVersion);
  }, [demoLeaderboard, boardView, internalSuites, boardSuites, boardVersion]);

  const visibleAwaitingListing = useMemo(
    () => filterSuitesByDatasetVersion(awaitingListingVisible, boardVersion),
    [awaitingListingVisible, boardVersion],
  );

  const emptyTitle = boardVersion
    ? `No suite runs for ${boardVersionLabel(boardVersion, versions)}`
    : boardView === "internal" && !demoLeaderboard
      ? "No internal suite runs"
      : undefined;
  const emptyBody = boardVersion
    ? "No matching suite runs for this Dataset version on this board. All versions still lists every row that passed the board gate."
    : boardView === "internal" && !demoLeaderboard
      ? "Caller-visible incomplete or draft-bound suite uploads appear here. Complete, release-bound rows stay on Public after listing approval. Task Jobs and attempt evidence are unchanged."
      : undefined;
  const suiteOpener = demoLeaderboard ? undefined : onOpenSuite;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {demoLeaderboard ? (
            <p className="text-sm text-mute">
              Demo fixtures loaded (<code className="font-mono">?demo=1</code>)
              - mock pass@k rows for local smoke only; not Registry data.
            </p>
          ) : (
            <Select
              value={boardView}
              onValueChange={(next) => {
                if (next === "public" || next === "internal") {
                  onBoardViewChange(next);
                }
              }}
            >
              <SelectTrigger
                aria-label="Leaderboard visibility"
                className="h-9 w-auto min-w-[8.5rem]"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="public" mono={false}>
                  Public
                </SelectItem>
                <SelectItem value="internal" mono={false}>
                  Internal
                </SelectItem>
              </SelectContent>
            </Select>
          )}
          {boardVersionOptions.length > 0 ? (
            <Select
              value={boardVersion ?? ALL_BOARD_VERSIONS}
              onValueChange={onBoardVersionChange}
            >
              <SelectTrigger
                aria-label="Leaderboard dataset version"
                className="h-9 w-auto min-w-[8.5rem]"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="w-max min-w-0">
                <SelectItem value={ALL_BOARD_VERSIONS} mono={false}>
                  All versions
                </SelectItem>
                {boardVersionOptions.map(([ver, row]) => (
                  <SelectItem
                    key={ver}
                    value={ver}
                    trailing={
                      row?.created_at != null
                        ? formatDay(row.created_at)
                        : undefined
                    }
                  >
                    {boardVersionLabel(ver, versions)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : null}
          <BoardChartControls
            chart={boardChart}
            axis={paretoAxis}
            onChart={onBoardChartChange}
            onAxis={onParetoAxisChange}
          />
        </div>
        {boardChart === "table" ? (
          <TableColumnPicker
            options={LEADERBOARD_OPTIONAL_COLUMNS}
            value={leaderboardColumns}
            onChange={setLeaderboardColumns}
            ariaLabel="Optional leaderboard columns"
          />
        ) : null}
      </div>

      {boardView === "internal" && !demoLeaderboard ? (
        <p className="text-xs text-mute">
          Incomplete or draft-bound suite runs visible to you. Observational
          metrics only; not suite PASS. Public board still needs Dataset org
          listing approval.
        </p>
      ) : null}

      {boardChart === "waffle" ? (
        <LeaderboardWaffle
          suites={activeSuites}
          datasetId={datasetId}
          onOpenSuite={suiteOpener}
          emptyTitle={emptyTitle}
          emptyBody={emptyBody}
        />
      ) : boardChart === "pareto" ? (
        <LeaderboardPareto
          suites={activeSuites}
          axis={paretoAxis}
          onOpenSuite={suiteOpener}
          emptyTitle={emptyTitle}
          emptyBody={emptyBody}
        />
      ) : (
        <LeaderboardTable
          suites={activeSuites}
          optionalColumns={leaderboardColumns}
          datasetId={datasetId}
          onOpenSuite={suiteOpener}
          emptyTitle={emptyTitle}
          emptyBody={emptyBody}
        />
      )}

      {boardView === "public" &&
      !demoLeaderboard &&
      visibleAwaitingListing.length > 0 ? (
        <div className="space-y-2">
          <p className="text-xs text-mute">
            Your complete release- or source-bound suites that are not listed
            yet. Request listing from the settings menu Share modal; Dataset org
            owners decide in Inbox.
          </p>
          <LeaderboardTable
            suites={visibleAwaitingListing}
            optionalColumns={leaderboardColumns}
            datasetId={datasetId}
            onOpenSuite={onOpenSuite}
          />
        </div>
      ) : null}
    </div>
  );
}
