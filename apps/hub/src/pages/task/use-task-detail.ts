import { useEffect, useMemo, useState } from "react";

import {
  decodeFileContent,
  environmentFromOverlay,
  getPackageFile,
  hasSharedFiles,
  listAttempts,
  listPackageFiles,
  listPackageVersions,
  listSuites,
  pickPackageVersion,
  RegistryHttpError,
  type FileItem,
  type PackageRelease,
} from "@/lib/api";
import {
  buildNestedTree,
  pathMatchesPrefixes,
  profileDocumentPaths,
  unionOverlayPrefixes,
  type TreeNode,
} from "@ageval/shared/lib/file-tree";
import {
  datasetRef,
  displayLabelsFromOverlay,
  reasoningEffortFromOverlay,
} from "@ageval/shared/lib/utils";

import type { TaskJobRow } from "./task-jobs-tab";

export type TaskTab = "readme" | "files" | "jobs";
export type FilesScope = "local" | "shared" | "overlays";

export function useTaskDetail(opts: {
  datasetId: string;
  taskId: string;
  token: string | null;
  requestedVersion: string | null;
  tab: TaskTab;
}) {
  const { datasetId, taskId, token, requestedVersion, tab } = opts;

  const [versions, setVersions] = useState<PackageRelease[]>([]);
  const [release, setRelease] = useState<PackageRelease | null>(null);
  const [fileItems, setFileItems] = useState<FileItem[]>([]);
  const [tree, setTree] = useState<TreeNode[]>([]);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<string | null>(null);
  const [fileNote, setFileNote] = useState<string | null>(null);
  const [treeLoading, setTreeLoading] = useState(false);
  const [fileLoading, setFileLoading] = useState(false);
  const [readmeLoading, setReadmeLoading] = useState(false);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [filesScope, setFilesScope] = useState<FilesScope>("local");
  const [overlayPrefixes, setOverlayPrefixes] = useState<string[]>([]);
  const [readme, setReadme] = useState<string | null>(null);
  const [jobs, setJobs] = useState<TaskJobRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  const localPrefix = `tasks/${taskId}`;
  const prefix =
    filesScope === "shared"
      ? "shared"
      : filesScope === "overlays"
        ? "overlays"
        : localPrefix;
  const sharedPresent = useMemo(() => hasSharedFiles(fileItems), [fileItems]);
  const localPresent = useMemo(
    () =>
      fileItems.some(
        (item) =>
          item.path === localPrefix || item.path.startsWith(`${localPrefix}/`),
      ),
    [fileItems, localPrefix],
  );
  const overlaysPresent = overlayPrefixes.length > 0;

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setError(null);
      setReadmeLoading(true);
      setOverlayPrefixes([]);
      setFileItems([]);
      try {
        const listed = await listPackageVersions(datasetId, token);
        if (!listed.length) {
          throw new RegistryHttpError(404, "not_found", "package not found");
        }
        const latest = pickPackageVersion(listed, requestedVersion);
        if (!latest) {
          throw new RegistryHttpError(404, "not_found", "package not found");
        }
        if (cancelled) return;
        setVersions(listed);
        setRelease(latest);
        if (latest.source_only || !latest.package_digest) {
          if (!cancelled) setReadme(null);
        } else {
          try {
            const r = await getPackageFile(
              datasetId,
              latest.package_digest,
              `${localPrefix}/README.md`,
              token,
            );
            if (!cancelled) setReadme(decodeFileContent(r));
          } catch {
            if (!cancelled) setReadme(null);
          }
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (!cancelled) setReadmeLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [datasetId, taskId, token, localPrefix, requestedVersion]);

  useEffect(() => {
    if (!release || tab !== "files") return;
    if (release.source_only || !release.package_digest) {
      setFileItems([]);
      setTree([]);
      setSelectedPath(null);
      setTreeLoading(false);
      return;
    }
    let cancelled = false;
    setTreeLoading(true);
    listPackageFiles(datasetId, release.package_digest, token)
      .then((files) => {
        if (!cancelled) setFileItems(files.items);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
        setFileItems([]);
      })
      .finally(() => {
        if (!cancelled) setTreeLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, token, tab, localPrefix]);

  useEffect(() => {
    if (
      !release ||
      !fileItems.length ||
      release.source_only ||
      !release.package_digest
    ) {
      setOverlayPrefixes([]);
      return;
    }
    const profilePaths = profileDocumentPaths(fileItems);
    if (!profilePaths.length) {
      setOverlayPrefixes([]);
      return;
    }
    let cancelled = false;
    Promise.all(
      profilePaths.map((path) =>
        getPackageFile(datasetId, release.package_digest, path, token)
          .then((file) => decodeFileContent(file) || "")
          .catch(() => ""),
      ),
    ).then((docs) => {
      if (!cancelled) setOverlayPrefixes(unionOverlayPrefixes(docs));
    });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, token, fileItems]);

  useEffect(() => {
    if (tab !== "jobs") return;
    let cancelled = false;
    setJobsLoading(true);
    Promise.all([
      listSuites(datasetId, token, { taskId }),
      listAttempts(datasetId, token, { taskId, standalone: true }),
    ])
      .then(([suites, attempts]) => {
        if (cancelled) return;
        const rows: TaskJobRow[] = [];
        for (const s of suites) {
          const hit = (s.task_refs || []).find((r) => r.task_id === taskId);
          if (!hit) continue;
          const derived = displayLabelsFromOverlay(s.job_overlay);
          rows.push({
            job_id: s.suite_run_id,
            job_kind: "suite",
            status: hit.status,
            score: hit.score,
            agent_label: derived.agent || s.agent_label,
            model_label: derived.model || s.model_label,
            reasoning_effort: reasoningEffortFromOverlay(s.job_overlay),
            environment: environmentFromOverlay(s.job_overlay),
            created_at: s.created_at,
            run_id: hit.run_id ?? null,
            has_attempt_content: Boolean(hit.has_attempt_content),
            dataset_ref: datasetRef(s.dataset_id, s.dataset_version),
            error: hit.error ?? null,
            limit: hit.limit ?? null,
          });
        }
        for (const a of attempts) {
          rows.push({
            job_id: a.run_id,
            job_kind: "attempt",
            status: a.status,
            score: a.score ?? null,
            agent_label: a.agent_label,
            model_label: a.model_label,
            fork: a.fork,
            replay: a.replay,
            environment: a.environment || null,
            created_at: a.created_at,
            run_id: a.run_id,
            has_attempt_content: true,
            dataset_ref: datasetRef(a.dataset_id, a.dataset_version),
            error: a.error ?? null,
            limit: a.limit ?? null,
          });
        }
        rows.sort((left, right) => {
          const lt =
            Date.parse(String(left.created_at ?? "")) ||
            Number(left.created_at) ||
            0;
          const rt =
            Date.parse(String(right.created_at ?? "")) ||
            Number(right.created_at) ||
            0;
          return rt - lt;
        });
        setJobs(rows);
      })
      .catch(() => {
        if (!cancelled) setJobs([]);
      })
      .finally(() => {
        if (!cancelled) setJobsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, taskId, token, tab]);

  useEffect(() => {
    if (!fileItems.length) return;
    if (filesScope === "overlays") {
      const matched = fileItems.filter(
        (item) =>
          item.type !== "dir" &&
          pathMatchesPrefixes(item.path, overlayPrefixes),
      );
      setTree(buildNestedTree(matched, "overlays"));
      const prefer =
        overlayPrefixes
          .map((path) =>
            matched.find(
              (item) => item.path === path || item.path.startsWith(`${path}/`),
            ),
          )
          .find(Boolean) || matched[0];
      setSelectedPath(prefer?.path ?? null);
      setFileContent(null);
      setFileNote(null);
      return;
    }
    const nextPrefix = filesScope === "shared" ? "shared" : localPrefix;
    setTree(buildNestedTree(fileItems, nextPrefix));
    const prefer =
      filesScope === "shared"
        ? fileItems.find((e) => e.path === "shared/README.md") ||
          fileItems.find(
            (e) => e.type !== "dir" && e.path.startsWith("shared/"),
          )
        : fileItems.find((e) => e.path === `${localPrefix}/task.yaml`) ||
          fileItems.find((e) => e.path === `${localPrefix}/README.md`) ||
          fileItems.find(
            (e) => e.type !== "dir" && e.path.startsWith(localPrefix + "/"),
          );
    setSelectedPath(prefer?.path ?? null);
    setFileContent(null);
    setFileNote(null);
  }, [filesScope, fileItems, localPrefix, overlayPrefixes]);

  useEffect(() => {
    const available: FilesScope[] = [];
    if (localPresent) available.push("local");
    if (sharedPresent) available.push("shared");
    if (overlaysPresent) available.push("overlays");
    if (!available.length) {
      if (filesScope !== "local") setFilesScope("local");
      return;
    }
    if (!available.includes(filesScope)) setFilesScope(available[0]);
  }, [filesScope, localPresent, overlaysPresent, sharedPresent]);

  useEffect(() => {
    if (
      !release ||
      !selectedPath ||
      release.source_only ||
      !release.package_digest
    ) {
      setFileContent(null);
      return;
    }
    let cancelled = false;
    setFileLoading(true);
    setFileNote(null);
    getPackageFile(datasetId, release.package_digest, selectedPath, token)
      .then((f) => {
        if (cancelled) return;
        setFileContent(decodeFileContent(f));
        if (f.truncated) {
          const full = f.size ?? 0;
          const shown = (f.content || "").length;
          setFileNote(
            full > 0
              ? `Truncated preview: showing first ~${shown.toLocaleString()} of ${full.toLocaleString()} bytes (Hub preview cap).`
              : "Truncated preview (Hub preview size cap).",
          );
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setFileContent(null);
        if (err instanceof RegistryHttpError) {
          setFileNote(`${err.code}: ${err.message}`);
        } else {
          setFileNote(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) setFileLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, filesScope, release, selectedPath, token]);

  return {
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
  };
}
