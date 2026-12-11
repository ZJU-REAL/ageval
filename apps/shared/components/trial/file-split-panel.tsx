import { useMemo, type RefObject } from "react";

import { FileSplitShell } from "@ageval/shared/components/file-split-shell";
import { FileTypeIcon } from "@ageval/shared/components/file-type-icon";
import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { Markdown } from "@ageval/shared/components/markdown";
import { CodeHighlight } from "@ageval/shared/lib/code-highlight";
import { buildNestedTree, type TreeNode } from "@ageval/shared/lib/file-tree";
import { isMarkdownPath } from "@ageval/shared/lib/markdown-frontmatter";
import type { TreeEntry } from "@ageval/shared/lib/trial-types";
import { cn } from "@ageval/shared/lib/utils";

import { ChecksFilePreview, parseChecksFile } from "./checks-panel";
import { actorLabel, type ActorRow } from "./types";

/** Skip heavy token highlight for huge bodies. */
const HIGHLIGHT_MAX_CHARS = 120_000;
const PLAIN_PREVIEW_MAX_CHARS = 400_000;
const EMPTY_ACTORS: ActorRow[] = [];

/**
 * Left nested file tree (Hub-style) + right code preview.
 * Preserves multi-role virtual profile grouping when groupByProfile is on.
 */
export function FileSplitPanel({
  tree,
  treeLoading,
  selectedPath,
  onSelect,
  fileContent,
  fileLoading,
  fileNote,
  groupByProfile = false,
  actors = EMPTY_ACTORS,
  apiGroups = null,
  panelRef,
  taskId = "",
  loadScript,
}: {
  tree: TreeEntry[];
  treeLoading: boolean;
  selectedPath: string | null;
  onSelect: (path: string) => void;
  fileContent: string | null;
  fileLoading: boolean;
  fileNote: string | null;
  groupByProfile?: boolean;
  actors?: ActorRow[];
  apiGroups?: Array<{
    key: string;
    profile_id?: string | null;
    label?: string;
  }> | null;
  panelRef?: RefObject<HTMLDivElement | null>;
  taskId?: string;
  loadScript?: (
    packagePath: string,
  ) => Promise<{ content: string | null; note?: string | null }>;
}) {
  const nestedRoots = useMemo((): TreeNode[] => {
    const files = tree.filter((e) => e.type !== "dir");
    if (files.length === 0) return [];

    // Multi-role Agent tab: virtual profile folders → nested path tree each.
    if (groupByProfile) {
      const profileKeys = new Set(
        files.map((e) => e.profile_id).filter((p): p is string => !!p),
      );
      if (profileKeys.size >= 2) {
        const actorByPid = new Map(
          actors.map((a) => [a.profile_id || "", a] as const),
        );
        const order: string[] = [];
        if (apiGroups && apiGroups.length > 0) {
          for (const g of apiGroups) {
            if (g.key && !order.includes(g.key)) order.push(g.key);
          }
        }
        for (const e of files) {
          const key = e.profile_id || "__ungrouped__";
          if (!order.includes(key)) order.push(key);
        }

        const roots: TreeNode[] = [];
        for (const key of order) {
          const groupFiles = files.filter(
            (e) => (e.profile_id || "__ungrouped__") === key,
          );
          const nested = buildNestedTree(
            groupFiles.map((e) => ({
              path: e.path,
              type: "file",
              size: e.size ?? 0,
            })),
          );
          const label =
            key === "__ungrouped__"
              ? "other"
              : (() => {
                  const actor = actorByPid.get(key);
                  return actor ? actorLabel(actor, key) : key;
                })();
          roots.push({
            name: label,
            path: `__profile__/${key}`,
            type: "dir",
            children: nested,
          });
        }
        return roots;
      }
    }

    return buildNestedTree(
      files.map((e) => ({ path: e.path, type: "file", size: e.size ?? 0 })),
    );
  }, [tree, groupByProfile, actors, apiGroups]);

  const selectedName = selectedPath
    ? selectedPath.split("/").pop() || selectedPath
    : null;

  const previewTooLarge =
    fileContent != null && fileContent.length > HIGHLIGHT_MAX_CHARS;
  const previewDisplay =
    fileContent == null
      ? null
      : fileContent.length > PLAIN_PREVIEW_MAX_CHARS
        ? fileContent.slice(0, PLAIN_PREVIEW_MAX_CHARS) +
          `\n\n… truncated for preview (${fileContent.length.toLocaleString()} chars total)`
        : fileContent;
  const parsedChecks =
    !fileLoading && !previewTooLarge
      ? parseChecksFile(selectedPath, fileContent)
      : null;

  return (
    <FileSplitShell
      tree={nestedRoots}
      treeLoading={treeLoading}
      selectedPath={selectedPath}
      onSelect={onSelect}
      panelRef={panelRef}
      panelClassName="min-h-[360px] md:h-[70vh] md:min-h-[70vh] md:max-h-[70vh]"
    >
      <div
        className={cn(
          "flex flex-col min-h-[200px] md:min-h-0 md:h-full",
          "overflow-hidden",
        )}
      >
        {selectedPath && !parsedChecks ? (
          <div className="px-3 py-2 border-b border-hairline text-[12px] text-mute shrink-0 bg-canvas flex items-center gap-2">
            <FileTypeIcon name={selectedName || selectedPath} kind="file" />
            <TruncateTip text={selectedPath} className="text-ink" />
          </div>
        ) : null}
        <div
          className={cn(
            "p-0 flex-1 min-h-0",
            parsedChecks ? "overflow-hidden" : "overflow-auto",
          )}
        >
          {fileLoading ? (
            <p className="text-sm text-mute p-3">Loading file…</p>
          ) : parsedChecks ? (
            <ChecksFilePreview
              checks={parsedChecks}
              taskId={taskId}
              loadScript={loadScript}
            />
          ) : (
            <>
              {fileNote ? (
                <p className="text-xs text-mute px-3 pt-2">{fileNote}</p>
              ) : null}
              {previewTooLarge && fileContent != null ? (
                <p className="text-xs text-mute px-3 pt-2">
                  Large file ({fileContent.length.toLocaleString()} chars) -
                  plain preview without highlighting
                  {fileContent.length > PLAIN_PREVIEW_MAX_CHARS
                    ? `, first ${PLAIN_PREVIEW_MAX_CHARS.toLocaleString()} chars`
                    : ""}
                  .
                </p>
              ) : null}
              {previewDisplay != null && isMarkdownPath(selectedPath) ? (
                <div className="p-4">
                  <Markdown
                    source={previewDisplay}
                    className="border-0 rounded-none p-0"
                  />
                </div>
              ) : previewDisplay != null ? (
                <pre
                  className={cn(
                    "m-0 p-3 min-h-full overflow-auto",
                    "whitespace-pre-wrap break-words font-mono text-[12px] leading-5",
                    "bg-code-bg text-shell-plain",
                  )}
                >
                  <code className="font-mono">
                    {previewTooLarge ? (
                      <span className="text-shell-plain">{previewDisplay}</span>
                    ) : (
                      <CodeHighlight
                        path={selectedPath}
                        content={previewDisplay}
                      />
                    )}
                  </code>
                </pre>
              ) : (
                <p className="text-sm text-mute p-3">Select a file to preview.</p>
              )}
            </>
          )}
        </div>
      </div>
    </FileSplitShell>
  );
}
