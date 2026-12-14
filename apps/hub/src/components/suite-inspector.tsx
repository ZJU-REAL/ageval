import { Link } from "react-router-dom";

import { BuiltinMark } from "@/components/builtin-mark";
import { CodeFence } from "@/components/code-fence";
import { JobOverlayPreview } from "@/components/overlay-file-panel";
import { ResultOwnerOps } from "@/components/result-owner-ops";
import { SuiteJobsList, shortSuiteId } from "@/components/suite-jobs-list";
import { agentPackageHref } from "@/lib/agent-models";
import {
  encodeDatasetId,
  environmentFromOverlay,
  formatJobOverlayModel,
  overlayAgentProfiles,
  pluginsUsedBySuite,
  uniqueAgentRefs,
  type PackageRelease,
  type SuiteRow,
} from "@/lib/api";
import { getToken } from "@/lib/auth";
import { harnessHref, modelCatalogHref } from "@/lib/links";
import { BrandMark } from "@ageval/shared/components/brand-mark";
import { HarnessLabel } from "@ageval/shared/components/harness-label";
import { TruncateTip } from "@ageval/shared/components/hover-tip";
import { ModelLabel } from "@ageval/shared/components/model-label";
import { UnderlineTabs } from "@ageval/shared/components/underline-tabs";
import { resolveMechanismMark } from "@ageval/shared/lib/brand-marks";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import {
  displayLabelsFromOverlay,
  formatScore,
  reasoningEffortFromOverlay,
} from "@ageval/shared/lib/utils";

export { shortSuiteId } from "@/components/suite-jobs-list";

export type SuiteInspectorTab = "profiles" | "plugin" | "jobs" | "share";

export function suiteDetailPath(
  datasetId: string,
  suiteRunId: string,
  query?: Record<string, string | null | undefined>,
): string {
  const path = `/datasets/${encodeDatasetId(datasetId)}/suites/${encodeURIComponent(suiteRunId)}`;
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    const trimmed = (value || "").trim();
    if (trimmed) params.set(key, trimmed);
  }
  const suffix = params.toString();
  return suffix ? `${path}?${suffix}` : path;
}

function jobOverlayToProfilesYaml(overlay: SuiteRow["job_overlay"]): string {
  const profiles = overlayAgentProfiles(overlay);
  const environment = environmentFromOverlay(overlay);
  if (!environment && !Object.keys(profiles).length) {
    return "# no job_overlay on this suite\n";
  }
  const lines: string[] = ["format: ageval.profiles/1"];
  if (environment) lines.push(`environment: ${environment}`);
  lines.push("agent_profiles:");
  const roles = Object.keys(profiles).sort();
  if (roles.length === 0) {
    lines.push("  {}");
    return lines.join("\n") + "\n";
  }
  for (const role of roles) {
    const b = profiles[role];
    if (!b || typeof b !== "object") continue;
    lines.push(`  ${role}:`);
    if (b.executor != null) lines.push(`    executor: ${String(b.executor)}`);
    if (b.options && typeof b.options === "object" && b.options.entry != null) {
      lines.push("    options:");
      lines.push(`      entry: ${String(b.options.entry)}`);
    }
    if (b.model != null) lines.push(...formatJobOverlayModel(b.model));
    if (b.base_url != null) lines.push(`    base_url: ${String(b.base_url)}`);
    if (b.api_key != null) lines.push(`    api_key: ${String(b.api_key)}`);
    const overlays = Array.isArray(b.overlays)
      ? b.overlays.filter(Boolean)
      : [];
    if (overlays.length) {
      lines.push("    overlays:");
      for (const path of overlays) {
        lines.push(`      - ${String(path)}`);
      }
    }
  }
  return lines.join("\n") + "\n";
}

export function SuiteInspector({
  suite,
  datasetId,
  overlayDigest,
  pluginCatalog,
  orgId,
  canManage,
  tab,
  onTabChange,
  onSuiteUpdated,
  onSuiteDeleted,
  canDetachPerformance = false,
  onRemovePerformance,
}: {
  suite: SuiteRow;
  datasetId: string;
  overlayDigest?: string;
  pluginCatalog: PackageRelease[];
  orgId?: string | null;
  canManage: boolean;
  tab: SuiteInspectorTab;
  onTabChange: (tab: SuiteInspectorTab) => void;
  onSuiteUpdated?: (suiteRunId: string, patch: Partial<SuiteRow>) => void;
  onSuiteDeleted?: (suiteRunId: string) => void;
  canDetachPerformance?: boolean;
  onRemovePerformance?: () => void;
}) {
  const m = suite.metrics || {};
  const nTasks =
    typeof m.n_tasks === "number"
      ? m.n_tasks
      : Array.isArray(suite.task_refs)
        ? suite.task_refs.length
        : null;
  const nPass = typeof m.n_pass === "number" ? m.n_pass : null;
  const derived = displayLabelsFromOverlay(suite.job_overlay);
  const agentText = derived.agent || suite.agent_label || "";
  const modelText = derived.model || suite.model_label || "";
  const runtimeLinks = uniqueAgentRefs(suite.agent_refs);
  const harnessTo = runtimeLinks[0]
    ? agentPackageHref(runtimeLinks[0].package_id)
    : harnessHref(agentText);
  const modelTo = modelCatalogHref(modelText);
  const environment = environmentFromOverlay(suite.job_overlay) || "";
  const environmentKey = resolveMechanismMark(environment);
  const yamlText = jobOverlayToProfilesYaml(suite.job_overlay);
  const plugins = pluginsUsedBySuite(suite, pluginCatalog, orgId);
  const rehydrateScript = [
    "# Export this suite's job binding as profiles.yaml (locators only; no secrets)",
    `ageval results export-profiles ${suite.suite_run_id} --out profiles.from-suite.yaml`,
    "",
    "# Re-run with that binding (fill Dataset .env locally for credentials)",
    "ageval run <dataset-root> --profiles profiles.from-suite.yaml",
    "",
  ].join("\n");
  const tabItems: { id: SuiteInspectorTab; label: string }[] = [
    { id: "profiles", label: "Profiles" },
    { id: "plugin", label: "Plugin" },
    { id: "jobs", label: "Jobs" },
  ];
  if (canManage) tabItems.push({ id: "share", label: "Share" });

  return (
    <div className="space-y-5">
      <div className="blob-panel p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-mute">
              <span>{datasetId}</span>
              <span aria-hidden>/</span>
              <TruncateTip
                text={shortSuiteId(suite.suite_run_id)}
                copyValue={suite.suite_run_id}
                copyable
              />
            </div>
            <h1 className="truncate font-serif text-2xl font-bold tracking-[-0.025em] text-ink">
              {agentText && modelText
                ? `${agentText} · ${modelText}`
                : suite.suite_run_id}
            </h1>
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm text-ink">
              {environmentKey ? (
                <BrandMark
                  mark={{ kind: "catalog", id: environmentKey }}
                  size={16}
                />
              ) : null}
              <HarnessLabel value={agentText} to={harnessTo} empty="-" />
              <span className="text-mute" aria-hidden>
                ·
              </span>
              <ModelLabel
                value={modelText}
                effort={reasoningEffortFromOverlay(suite.job_overlay)}
                to={modelTo}
              />
              {environment ? (
                <>
                  <span className="text-mute" aria-hidden>
                    ·
                  </span>
                  <span className="font-mono text-xs text-body">{environment}</span>
                </>
              ) : null}
            </div>
          </div>
          {canManage || canDetachPerformance ? (
            <div className="flex shrink-0 items-center gap-0.5">
              <ResultOwnerOps
                kind="suite"
                resultId={suite.suite_run_id}
                visibility={suite.visibility}
                complete={suite.complete}
                boundKind={suite.bound_kind}
                boardListed={suite.board_listed}
                jobOverlay={suite.job_overlay}
                canManage={canManage}
                canDetachPerformance={canDetachPerformance}
                onRemovePerformance={onRemovePerformance}
                variant="delete"
                token={getToken()}
                onDeleted={() => onSuiteDeleted?.(suite.suite_run_id)}
              />
            </div>
          ) : null}
        </div>
        <div className="mt-4 grid grid-cols-2 gap-3 border-t border-dashed border-hairline-strong pt-4 sm:grid-cols-4">
          <div>
            <div className="font-mono text-[10.5px] text-mute">Pass rate</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-link">
              {suite.pass_rate == null
                ? "-"
                : `${(Number(suite.pass_rate) * 100).toFixed(1)}%`}
            </div>
          </div>
          <div>
            <div className="font-mono text-[10.5px] text-mute">Mean score</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-ink">
              {formatScore(suite.mean_score)}
            </div>
          </div>
          <div>
            <div className="font-mono text-[10.5px] text-mute">Tasks</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-ink">
              {nPass != null && nTasks != null
                ? `${nPass}/${nTasks}`
                : nTasks != null
                  ? String(nTasks)
                  : "-"}
            </div>
          </div>
          <div>
            <div className="font-mono text-[10.5px] text-mute">Environment</div>
            <div className="mt-1 font-mono text-sm font-medium text-ink">
              {environment || "-"}
            </div>
          </div>
        </div>
      </div>
      <UnderlineTabs
        ariaLabel="Suite details"
        value={tab}
        onChange={onTabChange}
        items={tabItems}
      />
      {tab === "profiles" ? (
        <div className="space-y-3">
          <CodeFence
            path="profiles.yaml"
            content={yamlText}
            maxHeightClass="max-h-[min(50vh,28rem)]"
          />
          <CodeFence
            path="rehydrate.sh"
            content={rehydrateScript}
            maxHeightClass="max-h-56"
          />
          <JobOverlayPreview
            overlay={suite.job_overlay}
            datasetId={datasetId}
            datasetDigest={overlayDigest || ""}
          />
        </div>
      ) : tab === "plugin" ? (
        <div className="space-y-2">
          {plugins.length === 0 ? (
            <p className="text-sm text-mute">
              No plugins recorded for this job.
            </p>
          ) : (
            <ul className="blob-panel divide-y divide-hairline-soft overflow-hidden">
              {plugins.map((p) => {
                const bundled = pluginCatalog.some(
                  (row) => row.dataset_id === p.plugin_id && row.builtin,
                );
                return (
                  <li key={p.plugin_id}>
                    <Link
                      to={`/plugins/${encodeDatasetId(p.plugin_id)}`}
                      className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm transition-colors duration-150 ease-smooth hover:bg-row-hover"
                    >
                      <span
                        className={`inline-flex min-w-0 items-center gap-1.5 ${INTERNAL_LINK_CLASS}`}
                      >
                        {p.plugin_id}
                        {bundled ? <BuiltinMark /> : null}
                      </span>
                      <span className="text-xs text-mute">
                        {bundled
                          ? "bundled"
                          : p.version
                            ? `v${p.version}`
                            : "marketplace"}
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ) : tab === "share" ? (
        <div className="space-y-4">
          <ResultOwnerOps
            kind="suite"
            resultId={suite.suite_run_id}
            visibility={suite.visibility}
            complete={suite.complete}
            boundKind={suite.bound_kind}
            boardListed={suite.board_listed}
            jobOverlay={suite.job_overlay}
            canManage
            variant="panel"
            token={getToken()}
            onVisibility={(next) =>
              onSuiteUpdated?.(suite.suite_run_id, {
                visibility: next,
              })
            }
            onAttached={(row) => onSuiteUpdated?.(suite.suite_run_id, row)}
          />
        </div>
      ) : (
        <SuiteJobsList suite={suite} datasetId={datasetId} />
      )}
    </div>
  );
}
