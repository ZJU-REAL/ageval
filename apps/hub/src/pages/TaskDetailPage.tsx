import { useMemo } from "react";
import { useParams, useSearchParams } from "react-router-dom";

import { FileSplitPanel } from "@/components/file-split-panel";
import { CatalogHead } from "@/components/page-head";
import { VersionSwitcher } from "@/components/version-switcher";
import { decodeDatasetId } from "@/lib/api";
import { getToken } from "@/lib/auth";
import { CommandStrip } from "@ageval/shared/components/command-strip";
import { Markdown } from "@ageval/shared/components/markdown";
import { PillTabs } from "@ageval/shared/components/ui/pill-tabs";
import { UnderlineTabs } from "@ageval/shared/components/underline-tabs";

import { TaskJobsTab } from "./task/task-jobs-tab";
import {
  useTaskDetail,
  type FilesScope,
  type TaskTab,
} from "./task/use-task-detail";

function FilesScopeSwitch({
  filesScope,
  onChange,
  localPresent,
  sharedPresent,
  overlaysPresent,
}: {
  filesScope: FilesScope;
  onChange: (next: FilesScope) => void;
  localPresent: boolean;
  sharedPresent: boolean;
  overlaysPresent: boolean;
}) {
  const items = [
    ...(localPresent ? ([{ id: "local" as const, label: "Local" }] as const) : []),
    ...(sharedPresent
      ? ([{ id: "shared" as const, label: "Shared" }] as const)
      : []),
    ...(overlaysPresent
      ? ([{ id: "overlays" as const, label: "Overlays" }] as const)
      : []),
  ];
  if (items.length < 2) return null;
  return (
    <PillTabs
      items={items}
      value={filesScope}
      onChange={onChange}
      ariaLabel="Files scope"
    />
  );
}

export function TaskDetailPage() {
  const { datasetId: rawId, taskId: rawTask } = useParams();
  const datasetId = decodeDatasetId(rawId || "");
  const taskId = decodeURIComponent(rawTask || "");
  const [search, setSearch] = useSearchParams();
  const tab = (search.get("tab") as TaskTab) || "readme";
  const requestedVersion = search.get("v");
  const token = getToken();
  const jobOffsetRaw = Number.parseInt(search.get("offset") || "0", 10);
  const jobOffset =
    tab === "jobs" && Number.isFinite(jobOffsetRaw) && jobOffsetRaw > 0
      ? jobOffsetRaw
      : 0;

  const {
    versions,
    release,
    tree,
    selectedPath,
    setSelectedPath,
    fileContent,
    fileNote,
    treeLoading,
    fileLoading,
    readmeLoading,
    jobsLoading,
    filesScope,
    setFilesScope,
    prefix,
    localPresent,
    sharedPresent,
    overlaysPresent,
    readme,
    jobs,
    error,
  } = useTaskDetail({ datasetId, taskId, token, requestedVersion, tab });

  const isSourceOnly = Boolean(
    release && (release.source_only || !release.package_digest),
  );

  const runCmd = useMemo(() => {
    if (!release) return `ageval run ${datasetId} --task ${taskId}`;
    return `ageval run ${datasetId}@${release.version} --task ${taskId}`;
  }, [datasetId, release, taskId]);

  function setTab(next: TaskTab) {
    const n = new URLSearchParams(search);
    if (next === "readme") n.delete("tab");
    else n.set("tab", next);
    if (next !== "jobs") n.delete("offset");
    setSearch(n, { replace: true });
  }

  function setJobOffset(next: number) {
    const n = new URLSearchParams(search);
    n.set("tab", "jobs");
    if (next <= 0) n.delete("offset");
    else n.set("offset", String(next));
    setSearch(n, { replace: true });
  }

  function setVersion(next: string) {
    const n = new URLSearchParams(search);
    n.set("v", next);
    setSearch(n, { replace: true });
  }

  const filesScopeSwitch =
    [localPresent, sharedPresent, overlaysPresent].filter(Boolean).length >=
    2 ? (
      <FilesScopeSwitch
        filesScope={filesScope}
        onChange={setFilesScope}
        localPresent={localPresent}
        sharedPresent={sharedPresent}
        overlaysPresent={overlaysPresent}
      />
    ) : undefined;

  return (
    <>
      <CatalogHead
        title="Datasets"
        crumbs={[
          { label: "Datasets", href: "/datasets" },
          {
            label: datasetId,
            href: `/datasets/${encodeURIComponent(datasetId)}${
              requestedVersion
                ? `?v=${encodeURIComponent(requestedVersion)}`
                : ""
            }`,
          },
          { label: taskId },
        ]}
      />
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">
            {taskId}
          </h1>
          <p className="text-xs text-mute mt-1">{datasetId}</p>
        </div>
        {versions.length > 0 ? (
          <VersionSwitcher
            versions={versions}
            value={release?.version || versions[0].version}
            onChange={setVersion}
          />
        ) : null}
      </div>

      <div className="mb-4 max-w-3xl">
        <CommandStrip command={runCmd} />
      </div>

      <UnderlineTabs
        className="mb-4"
        ariaLabel="Task sections"
        value={tab}
        onChange={setTab}
        items={[
          { id: "readme", label: "README" },
          { id: "files", label: "Files" },
          { id: "jobs", label: "Jobs" },
        ]}
      />

      {error ? <p className="text-sm text-error mb-4">{error}</p> : null}

      {tab === "readme" ? (
        readmeLoading ? (
          <p className="text-sm text-mute">Loading README…</p>
        ) : readme ? (
          <Markdown source={readme} />
        ) : isSourceOnly ? (
          <div className="blob-panel p-6 text-sm text-mute">
            This version is registered from a git source without an uploaded
            package archive.
          </div>
        ) : (
          <div className="blob-panel p-6 text-sm text-mute">
            No <code className="font-mono">tasks/{taskId}/README.md</code>;
            open the Files tab for <code className="font-mono">task.yaml</code>.
          </div>
        )
      ) : null}

      {tab === "files" ? (
        isSourceOnly ? (
          <div className="blob-panel p-6 text-sm text-mute">
            Files are not archived on Hub for git-source-only versions; inspect
            the pinned commit in the source repository.
          </div>
        ) : (
          <FileSplitPanel
            tree={tree}
            treeLoading={treeLoading}
            selectedPath={selectedPath}
            onSelect={setSelectedPath}
            fileContent={
              filesScope === "shared" && !sharedPresent
                ? "This Dataset has no shared/ tree in the published package digest."
                : fileContent
            }
            fileLoading={fileLoading}
            fileNote={
              filesScope === "shared" && !sharedPresent
                ? "no shared/"
                : fileNote
            }
            rootPrefix={prefix}
            headerEnd={filesScopeSwitch}
          />
        )
      ) : null}

      {tab === "jobs" ? (
        <TaskJobsTab
          datasetId={datasetId}
          taskId={taskId}
          jobs={jobs}
          jobsLoading={jobsLoading}
          jobOffset={jobOffset}
          onJobOffsetChange={setJobOffset}
        />
      ) : null}
    </>
  );
}
