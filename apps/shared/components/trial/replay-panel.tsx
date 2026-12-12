import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import type { TrialReplay } from "@ageval/shared/lib/trial-types";
import { formatScore } from "@ageval/shared/lib/utils";

function stringRecord(value: unknown): Record<string, string> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const out: Record<string, string> = {};
  for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
    if (typeof item === "string" && item.trim()) {
      out[key] = item.trim();
    }
  }
  return out;
}

function ignoreFieldsFrom(replay: TrialReplay): string[] {
  const raw = replay.comparator_options?.ignore_fields;
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function shortDigest(value?: string | null): string {
  const text = (value || "").trim();
  if (!text) return "-";
  return text.length > 22 ? `${text.slice(0, 22)}...` : text;
}

function evaluatorVerdictLabel(
  replay: TrialReplay,
  trialStatus?: string | null,
  trialScore?: number | null,
): string {
  if (replay.evaluated !== true) {
    return "Unevaluated (pass --evaluate to grade)";
  }
  const verdict = (trialStatus || "").toUpperCase() || "EVALUATED";
  const score = trialScore != null ? ` (${formatScore(trialScore)})` : "";
  return `${verdict}${score}`;
}

/** Diagnostic replay comparison panel shared by Viewer and Hub trial detail pages. */
export function ReplayPanel({
  replay,
  trialStatus,
  trialScore,
}: {
  replay?: TrialReplay | null;
  trialStatus?: string | null;
  trialScore?: number | null;
}) {
  if (!replay || !replay.parent_attempt_id?.trim()) return null;

  const status = (replay.status || "unknown").trim();
  const isBad = status === "diverged" || status === "error";
  const ignoreFields = ignoreFieldsFrom(replay);
  const srcServers = stringRecord(replay.source_mcp_servers);
  const tgtServers = stringRecord(replay.target_mcp_servers);
  const serverNames = Array.from(
    new Set([...Object.keys(srcServers), ...Object.keys(tgtServers)]),
  ).sort();
  const overrides =
    replay.applied_overrides &&
    typeof replay.applied_overrides === "object" &&
    !Array.isArray(replay.applied_overrides) &&
    Object.keys(replay.applied_overrides).length > 0
      ? replay.applied_overrides
      : null;
  const div = replay.first_divergence;
  const divField = (div?.field || replay.field || "").trim();
  const divOrdinal = div?.ordinal ?? replay.ordinal;
  const divArtifact = (div?.artifact_id || replay.artifact_id || "").trim();
  const divSummary = (div?.diff_summary || replay.state_diff_summary || "").trim();
  const executed = replay.actions_executed;
  const planned = replay.actions_planned;

  return (
    <div className="blob-panel p-4 space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-hairline pb-3">
        <div className="flex flex-wrap items-baseline gap-2">
          <h2 className="text-sm font-semibold text-ink">Replay comparison</h2>
          <span className={isBad ? "text-xs font-medium text-error" : "text-xs font-medium text-ink"}>
            {status}
          </span>
          {replay.tool_semantics ? (
            <span className="font-mono text-xs text-mute">
              {replay.tool_semantics_version || replay.tool_semantics}
            </span>
          ) : null}
        </div>
        <span className="text-xs text-mute">
          Diagnostic replay (excluded from fresh benchmark aggregates)
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="min-w-0">
          <div className="text-xs text-mute">Source attempt</div>
          <div className="mt-0.5 font-mono text-xs text-ink break-all">
            {replay.parent_attempt_id}
          </div>
        </div>
        <div className="min-w-0">
          <div className="text-xs text-mute">Evaluator verdict</div>
          <div className="mt-0.5 text-xs font-medium text-ink">
            {evaluatorVerdictLabel(replay, trialStatus, trialScore)}
          </div>
        </div>
        <div className="min-w-0">
          <div className="text-xs text-mute">Comparator</div>
          <div className="mt-0.5 font-mono text-xs text-body break-words">
            {replay.comparator || "-"}
          </div>
          {ignoreFields.length > 0 ? (
            <div className="mt-0.5 font-mono text-[11px] text-mute break-words">
              ignore: {ignoreFields.join(", ")}
            </div>
          ) : null}
        </div>
        <div className="min-w-0">
          <div className="text-xs text-mute">Actions</div>
          <div className="mt-0.5 font-mono text-xs tabular-nums text-ink">
            {executed != null && planned != null ? `${executed} / ${planned}` : "-"}
          </div>
          {replay.source_locked_config_digest || replay.child_locked_config_digest ? (
            <div className="mt-0.5 font-mono text-[11px] text-mute truncate">
              {shortDigest(replay.source_locked_config_digest)} -&gt;{" "}
              {shortDigest(replay.child_locked_config_digest)}
            </div>
          ) : null}
        </div>
      </div>

      {serverNames.length > 0 ? (
        <div className="space-y-1.5">
          <div className="text-xs font-medium text-body">MCP servers</div>
          <div className="overflow-hidden rounded-md border border-hairline">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Server</TableHead>
                  <TableHead>Source version</TableHead>
                  <TableHead>Target version</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {serverNames.map((name) => {
                  const src = srcServers[name] || "-";
                  const tgt = tgtServers[name] || "-";
                  const changed = src !== "-" && tgt !== "-" && src !== tgt;
                  return (
                    <TableRow key={name}>
                      <TableCell className="font-mono text-xs text-ink">{name}</TableCell>
                      <TableCell className="font-mono text-xs text-mute">{src}</TableCell>
                      <TableCell
                        className={changed ? "font-mono text-xs text-ink font-medium" : "font-mono text-xs text-body"}
                      >
                        {tgt}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        </div>
      ) : null}

      {overrides ? (
        <div className="space-y-1">
          <div className="text-xs font-medium text-body">Applied overrides</div>
          <pre className="m-0 overflow-x-auto rounded-md border border-hairline bg-canvas-soft p-2.5 font-mono text-[11px] leading-4 text-body">
            {JSON.stringify(overrides, null, 2)}
          </pre>
        </div>
      ) : null}

      {divField || divSummary ? (
        <div className="space-y-1.5 rounded-md border border-hairline bg-canvas-soft p-3">
          <div className="flex flex-wrap items-baseline gap-2">
            <span className="text-xs font-medium text-error">First divergence</span>
            <span className="font-mono text-xs text-ink">{divField || "semantic_diff"}</span>
            {divOrdinal != null ? (
              <span className="font-mono text-xs tabular-nums text-body">
                action #{divOrdinal}
              </span>
            ) : null}
            {div?.tool_call_id ? (
              <span className="font-mono text-xs text-mute">{div.tool_call_id}</span>
            ) : null}
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-body">
            {div?.server || div?.tool_name ? (
              <span>
                tool{" "}
                <code className="font-mono text-ink">
                  {div?.server ? `${div.server}/` : ""}
                  {div?.tool_name || ""}
                </code>
              </span>
            ) : null}
            {divArtifact ? (
              <span>
                artifact <code className="font-mono text-ink">{divArtifact}</code>
              </span>
            ) : null}
            {div?.path ? (
              <span>
                path <code className="font-mono text-ink">{div.path}</code>
              </span>
            ) : null}
          </div>
          {divSummary ? (
            <div className="font-mono text-xs leading-5 text-body break-words">{divSummary}</div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
