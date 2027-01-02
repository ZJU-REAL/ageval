import { useEffect, useMemo, useState } from "react";

import {
  decodeFileContent,
  getOrg,
  getPackageByDigest,
  getPackageFile,
  isPluginPackage,
  listPackageFiles,
  listPackageTasks,
  listPackageTasksByVersion,
  listPackageVersions,
  listSuites,
  pickPackageVersion,
  RegistryHttpError,
  TASK_PAGE_SIZE,
  type FileItem,
  type PackageRelease,
  type PackageTaskRow,
  type SuiteRow,
} from "@/lib/api";
import { buildNestedTree } from "@ageval/shared/lib/file-tree";

export type DatasetTab =
  | "readme"
  | "tasks"
  | "shared"
  | "overlays"
  | "hosted"
  | "leaderboard";

export function useDatasetDetail(opts: {
  datasetId: string;
  token: string | null;
  requestedVersion: string | null;
  tab: DatasetTab;
  taskOffset: number;
  taskQuery: string;
}) {
  const { datasetId, token, requestedVersion, tab, taskOffset, taskQuery } =
    opts;

  const [versions, setVersions] = useState<PackageRelease[]>([]);
  const [release, setRelease] = useState<PackageRelease | null>(null);
  const [taskRows, setTaskRows] = useState<PackageTaskRow[]>([]);
  const [taskTotal, setTaskTotal] = useState(0);
  const [hasShared, setHasShared] = useState(false);
  const [flagsReady, setFlagsReady] = useState(false);
  const [fileItems, setFileItems] = useState<FileItem[]>([]);
  const [readme, setReadme] = useState<string | null>(null);
  const [jobSuites, setJobSuites] = useState<SuiteRow[]>([]);
  const [boardSuites, setBoardSuites] = useState<SuiteRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [shellLoading, setShellLoading] = useState(true);
  const [readmeLoading, setReadmeLoading] = useState(false);
  const [tasksLoading, setTasksLoading] = useState(false);
  const [sharedSelected, setSharedSelected] = useState<string | null>(null);
  const [sharedContent, setSharedContent] = useState<string | null>(null);
  const [sharedNote, setSharedNote] = useState<string | null>(null);
  const [sharedFileLoading, setSharedFileLoading] = useState(false);
  const [prepareContent, setPrepareContent] = useState<string | null>(null);
  const [overlayPrefixes, setOverlayPrefixes] = useState<string[]>([]);
  const [canEditName, setCanEditName] = useState(false);
  const [canCheckSource, setCanCheckSource] = useState(false);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setShellLoading(true);
      setError(null);
      setFlagsReady(false);
      setHasShared(false);
      setTaskRows([]);
      setTaskTotal(0);
      setReadme(null);
      setOverlayPrefixes([]);
      try {
        const listed = await listPackageVersions(datasetId, token);
        if (!listed.length) {
          throw new RegistryHttpError(404, "not_found", "package not found");
        }
        const selected = pickPackageVersion(listed, requestedVersion);
        if (!selected) {
          throw new RegistryHttpError(404, "not_found", "package not found");
        }
        if (cancelled) return;
        setVersions(listed);
        const selectedIsSourceOnly = Boolean(
          selected.source_only || !selected.package_digest,
        );
        let meta: PackageRelease = selected;
        if (!selectedIsSourceOnly) {
          try {
            meta = await getPackageByDigest(
              datasetId,
              selected.package_digest,
              token,
            );
          } catch {
            /* version list fields may already include package_kind */
          }
        }
        if (isPluginPackage(meta) || isPluginPackage(selected)) {
          throw new RegistryHttpError(
            404,
            "not_found",
            "not a dataset package (open Plugin marketplace instead)",
          );
        }
        if (meta.package_kind === "agent" || selected.package_kind === "agent") {
          throw new RegistryHttpError(
            404,
            "not_found",
            "not a dataset package (open Agent hub instead)",
          );
        }
        const chosen = meta.package_digest ? meta : selected;
        setRelease(chosen);
        if (token && chosen.org_id) {
          try {
            const org = await getOrg(chosen.org_id, token);
            if (!cancelled) {
              const role = (org.role || "").toLowerCase();
              setCanEditName(role === "owner");
              setCanCheckSource(role === "owner" || role === "member");
            }
          } catch {
            if (!cancelled) {
              setCanEditName(false);
              setCanCheckSource(false);
            }
          }
        } else if (!cancelled) {
          setCanEditName(false);
          setCanCheckSource(false);
        }
        if (!cancelled) setShellLoading(false);

        if (chosen.source_only || !chosen.package_digest) {
          if (!cancelled) {
            setReadme(null);
            setReadmeLoading(false);
          }
        } else {
          setReadmeLoading(true);
          try {
            const readmeFile = await getPackageFile(
              datasetId,
              chosen.package_digest,
              "README.md",
              token,
            );
            if (!cancelled) setReadme(decodeFileContent(readmeFile));
          } catch {
            if (!cancelled) setReadme(null);
          } finally {
            if (!cancelled) setReadmeLoading(false);
          }
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
        setShellLoading(false);
        setReadmeLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [datasetId, token, requestedVersion]);

  useEffect(() => {
    if (!release) return;
    let cancelled = false;
    setTasksLoading(true);
    const taskOpts = {
      limit: TASK_PAGE_SIZE,
      offset: taskOffset,
      q: taskQuery,
    };
    const taskReq =
      release.source_only || !release.package_digest
        ? listPackageTasksByVersion(datasetId, release.version, token, taskOpts)
        : listPackageTasks(datasetId, release.package_digest, token, taskOpts);
    taskReq
      .then((page) => {
        if (cancelled) return;
        setTaskRows(page.items);
        setTaskTotal(page.total);
        setHasShared(page.has_shared);
        setOverlayPrefixes(page.overlay_prefixes);
        setFlagsReady(true);
      })
      .catch(() => {
        if (cancelled) return;
        setTaskRows([]);
        setTaskTotal(0);
        setHasShared(false);
        setOverlayPrefixes([]);
        setFlagsReady(true);
      })
      .finally(() => {
        if (!cancelled) setTasksLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, token, taskOffset, taskQuery]);

  useEffect(() => {
    if (!release || tab !== "leaderboard") return;
    let cancelled = false;
    Promise.all([
      listSuites(datasetId, token),
      listSuites(datasetId, token, { board: true }),
    ])
      .then(([jobs, board]) => {
        if (cancelled) return;
        setJobSuites(jobs);
        setBoardSuites(board);
      })
      .catch(() => {
        if (cancelled) return;
        setJobSuites([]);
        setBoardSuites([]);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, token, tab, release]);

  useEffect(() => {
    if (
      !release ||
      tab !== "shared" ||
      release.source_only ||
      !release.package_digest
    ) {
      return;
    }
    let cancelled = false;
    listPackageFiles(datasetId, release.package_digest, token)
      .then((files) => {
        if (cancelled) return;
        setFileItems(files.items);
        const prefer =
          files.items.find((e) => e.path === "shared/README.md") ||
          files.items.find(
            (e) => e.type !== "dir" && e.path.startsWith("shared/"),
          );
        setSharedSelected(prefer?.path ?? null);
      })
      .catch(() => {
        if (!cancelled) setFileItems([]);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, token, tab]);

  useEffect(() => {
    if (!release?.prepare || release.source_only || !release.package_digest) {
      setPrepareContent(null);
      return;
    }
    let cancelled = false;
    getPackageFile(datasetId, release.package_digest, release.prepare, token)
      .then((f) => {
        if (!cancelled) setPrepareContent(decodeFileContent(f));
      })
      .catch(() => {
        if (!cancelled) setPrepareContent(null);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, token]);

  useEffect(() => {
    if (
      !release ||
      !sharedSelected ||
      tab !== "shared" ||
      !hasShared ||
      release.source_only ||
      !release.package_digest
    ) {
      setSharedContent(null);
      return;
    }
    let cancelled = false;
    setSharedFileLoading(true);
    setSharedNote(null);
    getPackageFile(datasetId, release.package_digest, sharedSelected, token)
      .then((f) => {
        if (cancelled) return;
        setSharedContent(decodeFileContent(f));
        if (f.truncated) {
          const full = f.size ?? 0;
          const shown = (f.content || "").length;
          setSharedNote(
            full > 0
              ? `Truncated preview: showing first ~${shown.toLocaleString()} of ${full.toLocaleString()} bytes (Hub preview cap).`
              : "Truncated preview (Hub preview size cap).",
          );
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setSharedContent(null);
        if (err instanceof RegistryHttpError) {
          setSharedNote(`${err.code}: ${err.message}`);
        } else {
          setSharedNote(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) setSharedFileLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, release, sharedSelected, token, tab, hasShared]);

  const sharedTree = useMemo(
    () => buildNestedTree(fileItems, "shared"),
    [fileItems],
  );

  return {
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
  };
}
