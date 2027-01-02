import { useEffect, useMemo, useState } from "react";
import {
  Link,
  Navigate,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";

import { DescriptionEditor } from "@/components/description-editor";
import { DisplayNameEditor } from "@/components/display-name-editor";
import { FileSplitPanel } from "@/components/file-split-panel";
import { HostedRunPanel } from "@/components/hosted-run-panel";
import { OfficialMark } from "@/components/official-mark";
import { OverlayFilePanel } from "@/components/overlay-file-panel";
import { PackageOwnerOps } from "@/components/package-owner-ops";
import { CatalogHead } from "@/components/page-head";
import { suiteDetailPath } from "@/components/suite-inspector";
import { VersionSwitcher } from "@/components/version-switcher";
import {
  decodeDatasetId,
  encodeDatasetId,
  pickPackageVersion,
  splitPackageId,
  updatePackageDescription,
  updatePackageDisplayName,
  versionLabel,
} from "@/lib/api";
import { getToken } from "@/lib/auth";
import {
  parseBoardChart,
  parseParetoAxis,
  type BoardChart,
  type ParetoAxis,
} from "@ageval/shared/lib/leaderboard-charts";
import { CommandStrip } from "@ageval/shared/components/command-strip";
import { LoadingState } from "@ageval/shared/components/empty-state";
import { Markdown } from "@ageval/shared/components/markdown";
import { UnderlineTabs } from "@ageval/shared/components/underline-tabs";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";

import {
  ALL_BOARD_VERSIONS,
  DatasetLeaderboardTab,
  type BoardView,
} from "./dataset/dataset-leaderboard-tab";
import { DatasetTasksTab } from "./dataset/dataset-tasks-tab";
import { DatasetGitSourcePanel } from "./dataset/git-source-panel";
import { useDatasetDetail, type DatasetTab } from "./dataset/use-dataset-detail";

export function DatasetDetailPage() {
  const navigate = useNavigate();
  const { datasetId: rawId } = useParams();
  const datasetId = decodeDatasetId(rawId || "");
  const [search, setSearch] = useSearchParams();
  const tab = (search.get("tab") as DatasetTab) || "readme";
  const requestedVersion = search.get("v");
  const boardView: BoardView =
    search.get("board") === "internal" ? "internal" : "public";
  const boardChart: BoardChart = parseBoardChart(search.get("chart"));
  const paretoAxis: ParetoAxis = parseParetoAxis(search.get("axis"));
  /** Local smoke: `?tab=leaderboard&demo=1` injects mock k-metric rows. */
  const demoLeaderboard = search.get("demo") === "1";
  const requestedBoardVersion = (search.get("dataset_version") || "").trim();
  const boardVersion =
    requestedBoardVersion && requestedBoardVersion !== ALL_BOARD_VERSIONS
      ? requestedBoardVersion
      : null;

  const [taskQuery, setTaskQuery] = useState("");
  const token = getToken();
  const packageParts = useMemo(() => splitPackageId(datasetId), [datasetId]);
  const taskOffsetRaw = Number.parseInt(search.get("offset") || "0", 10);
  const taskOffset =
    tab === "tasks" && Number.isFinite(taskOffsetRaw) && taskOffsetRaw > 0
      ? taskOffsetRaw
      : 0;

  const {
    versions,
    setVersions,
    release,
    setRelease,
    taskRows,
    taskTotal,
    hasShared,
    flagsReady,
    overlayPrefixes,
    readme,
    jobSuites,
    boardSuites,
    error,
    shellLoading,
    readmeLoading,
    tasksLoading,
    sharedTree,
    sharedSelected,
    setSharedSelected,
    sharedContent,
    sharedNote,
    sharedFileLoading,
    prepareContent,
    canEditName,
    canCheckSource,
  } = useDatasetDetail({
    datasetId,
    token,
    requestedVersion,
    tab,
    taskOffset,
    taskQuery,
  });

  const runCmd = useMemo(() => {
    if (!release) return `ageval run ${datasetId}`;
    return `ageval run ${datasetId}@${release.version}`;
  }, [datasetId, release]);

  const isSourceOnly = Boolean(
    release && (release.source_only || !release.package_digest),
  );
  const sharedPresent = hasShared;
  const overlaysPresent = overlayPrefixes.length > 0;
  const suiteQuery = (search.get("suite") || "").trim();

  function setTab(next: DatasetTab) {
    const n = new URLSearchParams(search);
    if (next === "readme") n.delete("tab");
    else n.set("tab", next);
    if (next !== "leaderboard") {
      n.delete("board");
      n.delete("suite");
      n.delete("dataset_version");
      n.delete("chart");
      n.delete("axis");
    }
    if (next !== "tasks") n.delete("offset");
    setSearch(n, { replace: true });
  }

  // Stale ?tab=shared|overlays|hosted when unsupported -> fall back to README.
  useEffect(() => {
    if (!flagsReady) return;
    if (tab === "shared" && !sharedPresent) setTab("readme");
    if (tab === "overlays" && !overlaysPresent) setTab("readme");
    if (tab === "hosted" && isSourceOnly) setTab("readme");
  }, [flagsReady, tab, sharedPresent, overlaysPresent, isSourceOnly]);

  function setTaskOffset(next: number) {
    const n = new URLSearchParams(search);
    n.set("tab", "tasks");
    if (next <= 0) n.delete("offset");
    else n.set("offset", String(next));
    setSearch(n, { replace: true });
  }

  function setBoardView(next: BoardView) {
    const n = new URLSearchParams(search);
    n.set("tab", "leaderboard");
    if (next === "public") n.delete("board");
    else n.set("board", "internal");
    n.delete("suite");
    setSearch(n, { replace: true });
  }

  function openSuite(id: string | null) {
    if (!id) return;
    navigate(suiteDetailPath(datasetId, id));
  }

  function setBoardChart(next: BoardChart) {
    const n = new URLSearchParams(search);
    n.set("tab", "leaderboard");
    if (next === "table") n.delete("chart");
    else n.set("chart", next);
    if (next !== "pareto") n.delete("axis");
    setSearch(n, { replace: true });
  }

  function setParetoAxis(next: ParetoAxis) {
    const n = new URLSearchParams(search);
    n.set("tab", "leaderboard");
    n.set("chart", "pareto");
    if (next === "cost") n.delete("axis");
    else n.set("axis", next);
    setSearch(n, { replace: true });
  }

  function setBoardVersion(next: string) {
    const n = new URLSearchParams(search);
    n.set("tab", "leaderboard");
    if (!next || next === ALL_BOARD_VERSIONS) n.delete("dataset_version");
    else n.set("dataset_version", next);
    n.delete("suite");
    setSearch(n, { replace: true });
  }

  function setVersion(next: string) {
    const n = new URLSearchParams(search);
    n.set("v", next);
    setSearch(n, { replace: true });
  }

  function openTask(tid: string) {
    const qs = requestedVersion
      ? `?v=${encodeURIComponent(requestedVersion)}`
      : "";
    navigate(
      `/datasets/${encodeDatasetId(datasetId)}/tasks/${encodeURIComponent(tid)}${qs}`,
    );
  }

  if (datasetId && suiteQuery && !demoLeaderboard) {
    return <Navigate to={suiteDetailPath(datasetId, suiteQuery)} replace />;
  }

  return (
    <>
      <CatalogHead
        title="Datasets"
        crumbs={[
          { label: "Datasets", href: "/datasets" },
          { label: datasetId },
        ]}
      />
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <DisplayNameEditor
            value={release?.display_name?.trim() || packageParts.name}
            prefix={packageParts.org ? `${packageParts.org}/` : null}
            canEdit={Boolean(token && canEditName && release)}
            headingClassName="font-serif text-2xl font-bold tracking-[-0.024em] text-ink"
            afterTitle={
              release?.official ? <OfficialMark kind="dataset" /> : null
            }
            onSave={async (next) => {
              const updated = await updatePackageDisplayName(
                datasetId,
                next,
                token,
              );
              setRelease((prev) =>
                prev
                  ? { ...prev, display_name: updated.display_name || next }
                  : prev,
              );
            }}
          />
          {release ? (
            <p className="text-xs text-mute mt-1">
              <span>{versionLabel(release)}</span> · {release.visibility}
              {release.org_id ? (
                <>
                  {" "}
                  · org <span>{release.org_id}</span>
                </>
              ) : null}{" "}
              ·{" "}
              <span>
                {release.package_digest
                  ? `${release.package_digest.slice(0, 19)}…`
                  : release.eval_digest
                    ? `eval ${release.eval_digest.slice(0, 19)}…`
                    : "source only"}
              </span>
            </p>
          ) : null}
          {release ? (
            <div className="mt-3">
              <DescriptionEditor
                value={release.description || ""}
                canEdit={Boolean(token && canEditName)}
                maxLength={500}
                emptyLabel=""
                onSave={async (next) => {
                  const updated = await updatePackageDescription(
                    datasetId,
                    next,
                    token,
                  );
                  setRelease((prev) =>
                    prev ? { ...prev, description: updated.description } : prev,
                  );
                }}
              />
            </div>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {versions.length > 0 ? (
            <VersionSwitcher
              versions={versions}
              value={release?.version || versions[0].version}
              onChange={setVersion}
            />
          ) : null}
          {release && !isSourceOnly ? (
            <PackageOwnerOps
              packageId={datasetId}
              release={release}
              canManage={canEditName}
              token={token}
              onUpdated={(next) => setRelease(next)}
              onDeleted={() => {
                const rest = versions.filter(
                  (v) => v.version !== release.version,
                );
                if (!rest.length) {
                  navigate("/datasets");
                  return;
                }
                const next = pickPackageVersion(rest);
                setVersions(rest);
                if (next) setVersion(next.version);
              }}
              onReleased={(next) => {
                setRelease(next);
                setVersion(next.version);
              }}
            />
          ) : null}
        </div>
      </div>

      <div className="mb-4 max-w-3xl">
        <CommandStrip command={runCmd} />
      </div>

      {release ? (
        <DatasetGitSourcePanel
          datasetId={datasetId}
          release={release}
          prepareContent={prepareContent}
          canCheckSource={Boolean(token && canCheckSource)}
          token={token}
          onChecked={(updated) => {
            setRelease((prev) => (prev ? { ...prev, ...updated } : updated));
            setVersions((prev) =>
              prev.map((v) =>
                v.version === updated.version ? { ...v, ...updated } : v,
              ),
            );
          }}
        />
      ) : null}

      <UnderlineTabs
        className="mb-4"
        ariaLabel="Dataset sections"
        value={tab}
        onChange={setTab}
        items={[
          { id: "readme", label: "README" },
          { id: "tasks", label: "Tasks" },
          ...(sharedPresent
            ? ([{ id: "shared" as const, label: "Shared" }] as const)
            : []),
          ...(overlaysPresent
            ? ([{ id: "overlays" as const, label: "Overlays" }] as const)
            : []),
          ...(!isSourceOnly
            ? ([{ id: "hosted" as const, label: "Hosted" }] as const)
            : []),
          { id: "leaderboard", label: "Leaderboard" },
        ]}
      />

      {shellLoading ? (
        <LoadingState label="Loading dataset" />
      ) : error ? (
        <div className="space-y-2 text-sm">
          <p className="text-error">{error}</p>
          {error.includes("Plugin marketplace") || error.includes("plugin") ? (
            <p className="text-body">
              <Link
                to={`/plugins/${encodeDatasetId(datasetId)}`}
                className={INTERNAL_LINK_CLASS}
              >
                Open in Plugin marketplace
              </Link>
            </p>
          ) : null}
          {error.includes("Agent hub") || error.includes("agent") ? (
            <p className="text-body">
              <Link
                to={`/agents/${encodeDatasetId(datasetId)}`}
                className={INTERNAL_LINK_CLASS}
              >
                Open in Agent hub
              </Link>
            </p>
          ) : null}
        </div>
      ) : tab === "readme" ? (
        readmeLoading ? (
          <p className="text-sm text-mute">Loading README…</p>
        ) : readme ? (
          <Markdown source={readme} />
        ) : (
          <div className="blob-panel p-6 text-sm text-mute">
            {isSourceOnly
              ? "No archived README.md for git-source-only versions. View the repository at the pinned commit above."
              : "No README.md in this package."}
          </div>
        )
      ) : tab === "tasks" ? (
        <DatasetTasksTab
          taskRows={taskRows}
          taskTotal={taskTotal}
          tasksLoading={tasksLoading}
          taskQuery={taskQuery}
          taskOffset={taskOffset}
          onTaskQueryChange={setTaskQuery}
          onTaskOffsetChange={setTaskOffset}
          onOpenTask={openTask}
        />
      ) : tab === "shared" && sharedPresent ? (
        <FileSplitPanel
          tree={sharedTree}
          treeLoading={false}
          selectedPath={sharedSelected}
          onSelect={setSharedSelected}
          fileContent={sharedContent}
          fileLoading={sharedFileLoading}
          fileNote={sharedNote}
          rootPrefix="shared"
        />
      ) : tab === "overlays" && overlaysPresent && release ? (
        <div className="space-y-2">
          <p className="text-xs text-mute">
            Declared <code className="font-mono">overlays:</code> from package
            profiles. Prefix closure of the bound release. Read-only.
          </p>
          <OverlayFilePanel
            datasetId={datasetId}
            packageDigest={release.package_digest}
            prefixes={overlayPrefixes}
          />
        </div>
      ) : tab === "hosted" ? (
        release && !isSourceOnly ? (
          <HostedRunPanel
            datasetId={datasetId}
            version={release.version}
            releaseOrgId={release.org_id}
          />
        ) : release && isSourceOnly ? (
          <div className="blob-panel p-6 text-sm text-mute">
            Hosted runs require an uploaded package archive and are unavailable
            for git-source-only versions.
          </div>
        ) : (
          <p className="text-sm text-mute">Loading dataset…</p>
        )
      ) : (
        <DatasetLeaderboardTab
          datasetId={datasetId}
          versions={versions}
          jobSuites={jobSuites}
          boardSuites={boardSuites}
          boardView={boardView}
          boardVersion={boardVersion}
          boardChart={boardChart}
          paretoAxis={paretoAxis}
          demoLeaderboard={demoLeaderboard}
          onBoardViewChange={setBoardView}
          onBoardVersionChange={setBoardVersion}
          onBoardChartChange={setBoardChart}
          onParetoAxisChange={setParetoAxis}
          onOpenSuite={openSuite}
        />
      )}
    </>
  );
}
