import { useState } from "react";

import { Chip } from "@/components/ui/chip";
import { checkPackageSource, type PackageRelease } from "@/lib/api";
import { toastError } from "@/lib/toast-error";
import { Button } from "@ageval/shared/components/ui/button";
import { toast } from "@ageval/shared/components/ui/toast";
import { EXTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";

const SSH_GIT_URL =
  /^git@([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?):([A-Za-z0-9][A-Za-z0-9._/-]*)$/;

/** https base for commit-pinned links. Anything else stays plain text. */
function gitWebBase(gitUrl: string): string | null {
  const trimmed = gitUrl.trim();
  if (!trimmed || /[\s\\]/.test(trimmed)) return null;
  const ssh = trimmed.match(SSH_GIT_URL);
  const candidate = ssh
    ? `https://${ssh[1]}/${ssh[2].replace(/\.git$/, "")}`
    : trimmed.replace(/\.git$/, "");
  if (candidate.includes("@") || candidate.includes("..")) return null;
  let url: URL;
  try {
    url = new URL(candidate);
  } catch {
    return null;
  }
  if (
    url.protocol !== "https:" ||
    url.username ||
    url.password ||
    !url.hostname
  ) {
    return null;
  }
  return candidate;
}

function gitTreeUrl(release: PackageRelease): string | null {
  if (!release.git_url || !release.commit) return null;
  const base = gitWebBase(release.git_url);
  if (!base) return null;
  const sub = release.subdir ? `/${release.subdir}` : "";
  return `${base}/tree/${release.commit}${sub}`;
}

function gitBlobUrl(release: PackageRelease, path: string): string | null {
  if (!release.git_url || !release.commit) return null;
  const base = gitWebBase(release.git_url);
  if (!base) return null;
  const sub = release.subdir ? `${release.subdir}/` : "";
  return `${base}/blob/${release.commit}/${sub}${path}`;
}

export function DatasetGitSourcePanel({
  datasetId,
  release,
  prepareContent,
  canCheckSource,
  token,
  onChecked,
}: {
  datasetId: string;
  release: PackageRelease;
  prepareContent: string | null;
  canCheckSource: boolean;
  token: string | null;
  onChecked?: (updated: PackageRelease) => void;
}) {
  const [checking, setChecking] = useState(false);

  if (!release.git_url && !release.prepare && !release.source_only) return null;
  const treeHref = gitTreeUrl(release);
  const prepareHref = release.prepare
    ? gitBlobUrl(release, release.prepare)
    : null;

  async function runSourceCheck() {
    if (!token || checking) return;
    setChecking(true);
    try {
      const updated = await checkPackageSource(
        datasetId,
        release.version,
        token,
      );
      onChecked?.(updated);
      toast(
        updated.source_available === false
          ? "Source unreachable"
          : "Source reachable",
      );
    } catch (err) {
      toastError(err);
    } finally {
      setChecking(false);
    }
  }

  return (
    <div className="blob-panel mb-4 max-w-3xl space-y-2 p-4 text-sm">
      {release.git_url ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="flex flex-wrap items-center gap-2 min-w-0">
            <Chip size="sm">git source</Chip>
            {treeHref ? (
              <a
                className={EXTERNAL_LINK_CLASS}
                href={treeHref}
                target="_blank"
                rel="noreferrer"
              >
                {release.git_url}@{release.commit?.slice(0, 12)}
                {release.subdir ? ` · ${release.subdir}` : ""}
              </a>
            ) : (
              <span>{release.git_url}</span>
            )}
            {release.source_available === false ? (
              <span className="text-error">source unavailable</span>
            ) : null}
          </p>
          {canCheckSource && token ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={checking}
              onClick={() => void runSourceCheck()}
            >
              {checking ? "Checking…" : "Check source"}
            </Button>
          ) : null}
        </div>
      ) : null}
      {release.prepare ? (
        <div className="space-y-2">
          <p className="flex flex-wrap items-center gap-2">
            <Chip size="sm">prepare script</Chip>
            <code className="text-body">{release.prepare}</code>
            <span className="text-mute">runs only with --allow-prepare</span>
            {release.source_only && prepareHref ? (
              <a
                className={EXTERNAL_LINK_CLASS}
                href={prepareHref}
                target="_blank"
                rel="noreferrer"
              >
                view at commit
              </a>
            ) : null}
          </p>
          {prepareContent ? (
            <pre className="overflow-x-auto whitespace-pre-wrap text-body">
              {prepareContent}
            </pre>
          ) : null}
        </div>
      ) : null}
      {release.assets && release.assets.length > 0 ? (
        <div>
          <p className="text-mute">Declarative assets</p>
          <ul>
            {release.assets.map((asset) => (
              <li key={asset.path}>
                <code className="text-body">{asset.path}</code>{" "}
                <span className="text-mute">
                  sha256:{asset.sha256.slice(0, 12)}…
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
