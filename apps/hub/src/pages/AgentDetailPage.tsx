import { useCallback, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Settings } from "lucide-react";

import { BindingPreview } from "@/components/binding-preview";
import { BuiltinMark } from "@/components/builtin-mark";
import { DisplayNameEditor } from "@/components/display-name-editor";
import { EntityMarkControl } from "@/components/entity-mark-control";
import { FileSplitPanel } from "@/components/file-split-panel";
import { MarketplaceCounts } from "@/components/marketplace-counts";
import { ModelDirectory } from "@/components/model-directory";
import { OfficialMark } from "@/components/official-mark";
import { PackageOwnerOps } from "@/components/package-owner-ops";
import { CatalogHead } from "@/components/page-head";
import { PackageStarButton } from "@/components/star-toggle";
import { Chip } from "@/components/ui/chip";
import {
  bindingModel,
  formatAgentRunCommand,
  registeredModels,
} from "@/lib/agent-models";
import {
  decodeDatasetId,
  encodeDatasetId,
  isDraftRelease,
  listPackageVersions,
  splitPackageId,
  updatePackageDisplayName,
} from "@/lib/api";
import { getToken } from "@/lib/auth";
import { performanceCanonical } from "@/lib/model-appearances";
import { BrandMark } from "@ageval/shared/components/brand-mark";
import { CommandStrip } from "@ageval/shared/components/command-strip";
import { LoadingState } from "@ageval/shared/components/empty-state";
import { InlineMarkdown } from "@ageval/shared/components/markdown";
import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import { UnderlineTabs } from "@ageval/shared/components/underline-tabs";
import {
  entityHintFromPackage,
  markFromPackage,
} from "@ageval/shared/lib/brand-marks";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { joinOverlay, loadModelPin } from "@ageval/shared/lib/model-pin";

import { AgentPerformanceTab } from "./agent/agent-performance-tab";
import { PerformanceCollectModal } from "./agent/performance-collect-modal";
import { useAgentDetail } from "./agent/use-agent-detail";

type AgentTab = "overview" | "performance" | "files";

function parseAgentTab(raw: string | null): AgentTab {
  if (raw === "performance" || raw === "files") return raw;
  return "overview";
}

export function AgentDetailPage() {
  const { agentId: rawId } = useParams();
  const agentId = decodeDatasetId(rawId || "");
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedModel = (searchParams.get("model") || "").trim();
  const pageTab = parseAgentTab(searchParams.get("tab"));
  const token = getToken();
  const navigate = useNavigate();
  const [reloadAt, setReloadAt] = useState(0);
  const [collectOpen, setCollectOpen] = useState(false);
  const [modelQuery, setModelQuery] = useState("");

  const {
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
  } = useAgentDetail(agentId, token, reloadAt);

  const installCmd = useMemo(() => {
    if (!release) return `ageval agent install ${agentId}@<version>`;
    return `ageval agent install ${agentId}@${release.version}`;
  }, [agentId, release]);

  const runCmd = useMemo(
    () =>
      formatAgentRunCommand(
        agentId,
        release?.version || "<version>",
        selectedModel,
        { builtin },
      ),
    [agentId, release, selectedModel, builtin],
  );

  const formatBadge =
    preview?.format ||
    (release?.package_kind === "agent" ? "ageval.agent/1" : null);
  const packageParts = useMemo(() => splitPackageId(agentId), [agentId]);

  const binding = (preview?.binding || {}) as Record<string, unknown>;
  const hasBinding = Object.keys(binding).length > 0;
  const defaultModel = bindingModel(binding);
  const models = useMemo(
    () =>
      registeredModels(
        defaultModel,
        performances.map((row) => row.model),
        selectedModel,
      ),
    [performances, defaultModel, selectedModel],
  );
  const shownModels = useMemo(() => {
    const q = modelQuery.trim().toLowerCase();
    if (!q) return models;
    return models.filter((model) => model.toLowerCase().includes(q));
  }, [models, modelQuery]);

  const agentHref = useCallback(
    (next?: { model?: string | null; tab?: AgentTab }) => {
      const n = new URLSearchParams();
      const model = next && "model" in next ? next.model : selectedModel;
      const tab = next?.tab ?? pageTab;
      const m = (model || "").trim();
      if (m) n.set("model", m);
      if (tab !== "overview") n.set("tab", tab);
      const qs = n.toString();
      return `/agents/${encodeDatasetId(agentId)}${qs ? `?${qs}` : ""}`;
    },
    [agentId, pageTab, selectedModel],
  );

  const directoryRows = useMemo(() => {
    const pin = loadModelPin();
    return shownModels.map((model) => {
      const related = performances.filter(
        (row) => (row.model || "").trim() === model,
      );
      const stored = related
        .map((row) => performanceCanonical(row))
        .find(Boolean);
      return {
        overlay: model,
        canonical: stored || joinOverlay(model, pin).canonical,
        selected: model === selectedModel,
        isDefault: model === defaultModel,
        href: agentHref({
          model: model === selectedModel ? null : model,
        }),
      };
    });
  }, [shownModels, performances, selectedModel, defaultModel, agentHref]);

  function setTab(next: AgentTab) {
    const n = new URLSearchParams(searchParams);
    if (next === "overview") n.delete("tab");
    else n.set("tab", next);
    setSearchParams(n, { replace: true });
  }

  function openOverlayPath(declared: string) {
    const prefix = declared.endsWith("/") ? declared : `${declared}/`;
    const resolved =
      filePaths.find((p) => p === declared) ||
      filePaths.find((p) => p.startsWith(prefix)) ||
      declared;
    setSelectedPath(resolved);
    setTab("files");
  }

  return (
    <>
      <CatalogHead
        title="Agent hub"
        crumbs={[
          { label: "Agent hub", href: "/agents" },
          { label: agentId || "…" },
        ]}
      />

      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <DisplayNameEditor
              value={
                release?.display_name?.trim() ||
                preview?.label?.trim() ||
                packageParts.name
              }
              prefix={packageParts.org ? `${packageParts.org}/` : null}
              canEdit={Boolean(token && canEditName && release && !builtin)}
              headingClassName="font-serif text-2xl font-bold tracking-[-0.024em] text-ink"
              beforeTitle={
                builtin && release ? (
                  <BrandMark mark={markFromPackage(release)} size={24} />
                ) : release ? (
                  <EntityMarkControl
                    hint={entityHintFromPackage({
                      ...release,
                      agent_preview: preview || release.agent_preview,
                    })}
                    packageId={agentId}
                    token={token}
                    canEdit={Boolean(token && canEditName)}
                    onUpdated={(patch) => {
                      setRelease((prev) =>
                        prev
                          ? {
                              ...prev,
                              icon_key: patch.icon_key,
                              icon_github: patch.icon_github,
                            }
                          : prev,
                      );
                    }}
                  />
                ) : null
              }
              afterTitle={
                builtin ? (
                  <BuiltinMark />
                ) : release?.official ? (
                  <OfficialMark />
                ) : null
              }
              onSave={async (next) => {
                const updated = await updatePackageDisplayName(
                  agentId,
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
            {formatBadge ? (
              <Chip size="sm" className="font-medium">
                {formatBadge}
              </Chip>
            ) : null}
          </div>
          {release ? (
            <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-mute">
              <span>@{agentId}</span>
              {builtin ? null : (
                <>
                  <span aria-hidden>·</span>
                  <span>
                    {isDraftRelease(release) ? "draft" : `v${release.version}`}
                  </span>
                  <span aria-hidden>·</span>
                  <MarketplaceCounts
                    downloadCount={release.download_count}
                    favoriteCount={release.favorite_count}
                  />
                </>
              )}
              {release.org_id ? (
                <>
                  <span aria-hidden>·</span>
                  <span className="inline-flex items-center gap-1">
                    org{" "}
                    <Link
                      to={`/organizations/${encodeURIComponent(release.org_id)}`}
                      className={INTERNAL_LINK_CLASS}
                    >
                      {release.org_id}
                    </Link>
                    {release.official ? <OfficialMark kind="org" /> : null}
                  </span>
                </>
              ) : null}
            </div>
          ) : null}
        </div>
        {release ? (
          <div className="flex flex-wrap items-center justify-end gap-2">
            {builtin && collect?.can_edit ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setCollectOpen(true)}
              >
                <Settings className="h-4 w-4" aria-hidden />
                Collect
              </Button>
            ) : null}
            {!builtin ? (
              <>
                <PackageStarButton
                  packageId={agentId}
                  release={release}
                  onUpdated={(next) => {
                    setRelease((prev) =>
                      prev
                        ? {
                            ...prev,
                            favorited: next.favorited,
                            favorite_count: next.favorite_count,
                          }
                        : prev,
                    );
                  }}
                />
                <PackageOwnerOps
                  packageId={agentId}
                  release={release}
                  canManage={canEditName}
                  token={token}
                  onUpdated={(next) => setRelease(next)}
                  onDeleted={() => {
                    void listPackageVersions(agentId, token).then((rows) => {
                      if (!rows.length) navigate("/agents");
                      else setReloadAt((n) => n + 1);
                    });
                  }}
                  onReleased={() => setReloadAt((n) => n + 1)}
                />
              </>
            ) : null}
          </div>
        ) : null}
      </div>

      {loading && <LoadingState label="Loading agent" />}
      {error && (
        <div className="blob-panel p-4 text-sm">
          <p className="text-error font-medium">Could not load agent</p>
          <p className="mt-1 text-xs text-body">{error}</p>
          <p className="mt-3">
            <Link to="/agents" className={INTERNAL_LINK_CLASS}>
              ← Back to Agent hub
            </Link>
          </p>
        </div>
      )}

      {!loading && !error && release && (
        <div className="space-y-6">
          {preview?.description ? (
            <InlineMarkdown source={preview.description} />
          ) : null}

          <section className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="shrink-0 text-sm font-medium text-ink">Model</h2>
              {models.length > 0 ? (
                <Input
                  value={modelQuery}
                  onChange={(e) => setModelQuery(e.target.value)}
                  placeholder="Search models…"
                  aria-label="Search models"
                  className="h-9 w-[min(100%,24rem)] max-w-sm focus-visible:border-hairline"
                />
              ) : null}
            </div>
            <p className="text-xs text-mute">
              {builtin
                ? "Models from collected Dataset Leaderboard runs of this harness. Selecting one is query state on this page, not a second package."
                : "Package default plus models that appeared on consented plaza suites. Selecting one is query state on this harness page, not a second package."}
            </p>
            {models.length === 0 ? (
              <p className="text-sm text-mute">
                No registered model yet. The package default is empty.
              </p>
            ) : shownModels.length === 0 ? (
              <p className="text-sm text-mute">
                No models match &ldquo;{modelQuery.trim()}&rdquo;.
              </p>
            ) : (
              <ModelDirectory rows={directoryRows} />
            )}
          </section>

          <section className="space-y-2">
            {builtin ? null : <CommandStrip command={installCmd} />}
            <CommandStrip command={runCmd} />
            <p className="text-xs text-mute">
              {builtin ? (
                <>
                  Ships with ageval; no install. Bind a run with{" "}
                  <span>--agent</span>. Optional <span>--model</span> overrides
                  this run&apos;s model.
                </>
              ) : (
                <>
                  Install writes only the local cache; the harness binds per run
                  via <span>--agent</span>. Optional <span>--model</span>{" "}
                  overrides this run&apos;s model. <span>agent_ref</span> is
                  provenance, not fingerprint identity.
                </>
              )}
            </p>
          </section>

          <UnderlineTabs
            ariaLabel="Agent sections"
            value={pageTab}
            onChange={setTab}
            items={[
              { id: "overview", label: "Overview" },
              { id: "performance", label: "Performance" },
              { id: "files", label: "Files" },
            ]}
          />

          {pageTab === "overview" ? (
            <section className="space-y-2">
              <h2 className="text-sm font-medium text-ink">Job binding</h2>
              {hasBinding ? (
                <BindingPreview
                  binding={binding}
                  runModel={selectedModel}
                  onOpenOverlay={openOverlayPath}
                />
              ) : (
                <p className="text-sm text-mute">
                  No binding preview available.
                </p>
              )}
            </section>
          ) : null}

          {pageTab === "performance" ? (
            <AgentPerformanceTab
              agentId={agentId}
              builtin={builtin}
              selectedModel={selectedModel}
              performances={performances}
            />
          ) : null}

          {pageTab === "files" ? (
            <section className="space-y-2">
              <p className="text-xs text-mute">
                Read-only preview of this package, including any bundled{" "}
                <span>overlays/</span> files. Locator names only, never secret
                values.
              </p>
              <div className="blob-panel overflow-hidden">
                <FileSplitPanel
                  tree={tree}
                  treeLoading={treeLoading}
                  selectedPath={selectedPath}
                  onSelect={setSelectedPath}
                  fileContent={fileContent}
                  fileLoading={fileLoading}
                  fileNote={fileNote}
                />
              </div>
            </section>
          ) : null}
        </div>
      )}

      <PerformanceCollectModal
        open={collectOpen}
        agentId={agentId}
        token={token}
        initialMode={collect?.mode || "official"}
        onClose={() => setCollectOpen(false)}
        onSaved={(next) => {
          setCollect(next);
          setReloadAt((n) => n + 1);
        }}
      />
    </>
  );
}
