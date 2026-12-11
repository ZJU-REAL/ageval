import { useEffect, useState } from "react";

import {
  decodeFileContent,
  getBuiltinPackageFile,
  getOrg,
  getPackageByDigest,
  getPackageFile,
  isBuiltinPackage,
  listBuiltinPackageFiles,
  listPackageFiles,
  listPackageVersionsWithPerformances,
  RegistryHttpError,
  type AgentPerformance,
  type AgentPreview,
  type PackageRelease,
  type PerformanceCollect,
} from "@/lib/api";
import { buildNestedTree, type TreeNode } from "@ageval/shared/lib/file-tree";

export function useAgentDetail(
  agentId: string,
  token: string | null,
  reloadAt: number,
) {
  const [release, setRelease] = useState<PackageRelease | null>(null);
  const [preview, setPreview] = useState<AgentPreview | null>(null);
  const [tree, setTree] = useState<TreeNode[]>([]);
  const [filePaths, setFilePaths] = useState<string[]>([]);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<string | null>(null);
  const [fileNote, setFileNote] = useState<string | null>(null);
  const [treeLoading, setTreeLoading] = useState(true);
  const [fileLoading, setFileLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [canEditName, setCanEditName] = useState(false);
  const [performances, setPerformances] = useState<AgentPerformance[]>([]);
  const [collect, setCollect] = useState<PerformanceCollect | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setTreeLoading(true);
      setError(null);
      try {
        const listed = await listPackageVersionsWithPerformances(
          agentId,
          token,
          { packageKind: "agent" },
        );
        const versions = listed.items;
        if (!versions.length) {
          throw new RegistryHttpError(404, "not_found", "agent not found");
        }
        setPerformances(listed.performances);
        setCollect(listed.performanceCollect);
        const latest = [...versions].sort(
          (a, b) => (b.created_at ?? 0) - (a.created_at ?? 0),
        )[0];
        if (cancelled) return;

        if (isBuiltinPackage(latest)) {
          setRelease(latest);
          setPreview(latest.agent_preview || null);
          setCanEditName(false);
          const files = await listBuiltinPackageFiles(agentId, token, {
            packageKind: "agent",
          });
          if (cancelled) return;
          setTree(buildNestedTree(files.items));
          setFilePaths(
            files.items.filter((e) => e.type !== "dir").map((e) => e.path),
          );
          const prefer =
            files.items.find((e) => e.path === "agent.yaml") ||
            files.items.find((e) => e.path === "README.md") ||
            files.items.find((e) => e.type !== "dir");
          if (prefer) setSelectedPath(prefer.path);
          return;
        }

        let meta: PackageRelease = latest;
        try {
          meta = await getPackageByDigest(agentId, latest.package_digest, token);
        } catch {
          /* list meta is enough for non-preview fields */
        }
        if (cancelled) return;

        if (meta.package_kind && meta.package_kind !== "agent") {
          throw new RegistryHttpError(
            404,
            "not_found",
            "not an agent package (use Datasets / Plugins for other kinds)",
          );
        }

        setRelease(meta);
        setPreview(meta.agent_preview || null);
        if (token && meta.org_id) {
          try {
            const org = await getOrg(meta.org_id, token);
            if (!cancelled) {
              setCanEditName((org.role || "").toLowerCase() === "owner");
            }
          } catch {
            if (!cancelled) setCanEditName(false);
          }
        } else if (!cancelled) {
          setCanEditName(false);
        }

        const files = await listPackageFiles(
          agentId,
          latest.package_digest,
          token,
        );
        if (cancelled) return;
        setTree(buildNestedTree(files.items));
        setFilePaths(
          files.items.filter((e) => e.type !== "dir").map((e) => e.path),
        );
        const prefer =
          files.items.find((e) => e.path === "agent.yaml") ||
          files.items.find((e) => e.path === "README.md") ||
          files.items.find((e) => e.type !== "dir");
        if (prefer) setSelectedPath(prefer.path);
      } catch (err) {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
        setRelease(null);
        setPreview(null);
        setTree([]);
        setFilePaths([]);
        setPerformances([]);
        setCollect(null);
      } finally {
        if (!cancelled) {
          setLoading(false);
          setTreeLoading(false);
        }
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [agentId, token, reloadAt]);

  const packageDigest = release?.package_digest;
  const builtin = isBuiltinPackage(release);

  useEffect(() => {
    if (!selectedPath || (!builtin && !packageDigest)) {
      setFileContent(null);
      setFileNote(null);
      return;
    }
    let cancelled = false;
    setFileLoading(true);
    setFileNote(null);
    const pending = builtin
      ? getBuiltinPackageFile(agentId, selectedPath, token, {
          packageKind: "agent",
        })
      : getPackageFile(agentId, packageDigest || "", selectedPath, token);
    pending
      .then((f) => {
        if (cancelled) return;
        try {
          setFileContent(decodeFileContent(f));
        } catch {
          setFileContent(null);
          setFileNote("Could not decode file content.");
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
  }, [agentId, packageDigest, selectedPath, token, builtin]);

  return {
    release,
    setRelease,
    preview,
    tree,
    filePaths,
    selectedPath,
    setSelectedPath,
    fileContent,
    fileNote,
    treeLoading,
    fileLoading,
    error,
    loading,
    canEditName,
    performances,
    collect,
    setCollect,
    builtin,
  };
}
