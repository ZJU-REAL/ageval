import type { ReactNode } from "react";

import { FilePreview } from "@/components/file-preview";
import { FileSplitShell } from "@ageval/shared/components/file-split-shell";
import { FileTypeIcon } from "@ageval/shared/components/file-type-icon";
import type { TreeNode } from "@ageval/shared/lib/file-tree";
import { cn } from "@ageval/shared/lib/utils";

function displayPath(fullPath: string, rootPrefix?: string): string {
  const prefix = (rootPrefix || "").replace(/\/$/, "");
  if (prefix && fullPath.startsWith(prefix + "/")) {
    return fullPath.slice(prefix.length + 1);
  }
  return fullPath;
}

/**
 * Left nested tree + right code preview (Hub package files).
 */
export function FileSplitPanel({
  tree,
  treeLoading,
  selectedPath,
  onSelect,
  fileContent,
  fileLoading,
  fileNote,
  rootPrefix,
  headerEnd,
}: {
  tree: TreeNode[];
  treeLoading: boolean;
  selectedPath: string | null;
  onSelect: (path: string) => void;
  fileContent: string | null;
  fileLoading: boolean;
  fileNote: string | null;
  rootPrefix?: string;
  /** Replaces the default "N files" label (e.g. Local | Shared switch on Task Files). */
  headerEnd?: ReactNode;
}) {
  return (
    <FileSplitShell
      tree={tree}
      treeLoading={treeLoading}
      selectedPath={selectedPath}
      onSelect={onSelect}
      headerEnd={headerEnd}
      panelClassName="bg-canvas min-h-[360px] md:h-[75vh] md:min-h-[75vh] md:max-h-[75vh]"
    >
      <div
        className={cn(
          "flex flex-col min-h-[200px] md:min-h-0 md:h-full",
          "overflow-hidden bg-canvas",
        )}
      >
        {selectedPath ? (
          <div className="px-3 py-2 border-b border-hairline text-[12px] text-mute shrink-0 bg-canvas flex items-center gap-2">
            <FileTypeIcon
              name={selectedPath.split("/").pop() || selectedPath}
              kind="file"
            />
            <span className="truncate text-ink">
              {displayPath(selectedPath, rootPrefix)}
            </span>
          </div>
        ) : null}
        <div className="p-0 flex-1 min-h-0 overflow-auto bg-canvas">
          {fileLoading ? (
            <p className="text-sm text-mute p-3">Loading file…</p>
          ) : fileContent != null ? (
            <FilePreview
              path={selectedPath}
              content={fileContent}
              note={fileNote}
            />
          ) : selectedPath && fileNote ? (
            <div className="p-3 space-y-2">
              <p className="text-sm text-error font-mono break-words">{fileNote}</p>
              <p className="text-xs text-mute">
                Could not load this file for preview. Oversized package members
                should return a truncated head; other errors are shown above.
              </p>
            </div>
          ) : (
            <p className="text-sm text-mute p-3">Select a file to preview.</p>
          )}
        </div>
      </div>
    </FileSplitShell>
  );
}
