import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ScrollTable } from "@/components/scroll-table";
import {
  decodeFileContent,
  encodeDatasetId,
  getAttemptFile,
  type SuiteRow,
} from "@/lib/api";
import { clockFromSummaryJson, toArchivePath } from "@/lib/attempt-evidence";
import { getToken } from "@/lib/auth";
import { ScoreRing } from "@ageval/shared/components/score-ring";
import { Input } from "@ageval/shared/components/ui/input";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";
import { formatDay, formatScore } from "@ageval/shared/lib/utils";

const JOB_OPTIONAL_COLUMNS = [
  { id: "attempt", label: "Attempt" },
  { id: "started", label: "Started" },
  { id: "duration", label: "Duration" },
] as const;
const JOB_OPTIONAL_IDS = JOB_OPTIONAL_COLUMNS.map((col) => col.id);
const JOB_OPTIONAL_DEFAULT: typeof JOB_OPTIONAL_IDS = ["started", "duration"];

type AttemptClock = { started: string | null; duration: string | null };

/** Compact suite id for cells; full id in title. System ids are bare 8-hex. */
export function shortSuiteId(id: string): string {
  const raw = id.trim();
  if (/^[0-9a-f]+$/i.test(raw)) {
    return raw.length <= 8 ? raw : raw.slice(0, 8);
  }
  if (raw.length <= 12) return raw;
  return `${raw.slice(0, 10)}…`;
}

async function readAttemptClock(
  runId: string,
  token: string | null,
): Promise<AttemptClock> {
  const file = await getAttemptFile(
    runId,
    toArchivePath("summary.json", runId),
    token,
  );
  return clockFromSummaryJson(decodeFileContent(file));
}

function jobStartedAt(
  ref: NonNullable<SuiteRow["task_refs"]>[number],
  runId: string | null,
): string | null {
  const own = typeof ref.started_at === "string" ? ref.started_at.trim() : "";
  if (runId && runId === (ref.run_id || "").trim() && own) return own;
  if (runId) {
    for (const prev of ref.previous || []) {
      if (prev.run_id !== runId) continue;
      const started =
        typeof prev.started_at === "string" ? prev.started_at.trim() : "";
      if (started) return started;
    }
  }
  return own || null;
}

function suiteJobRows(suite: SuiteRow): Array<{
  key: string;
  taskId: string;
  runId: string | null;
  status: string | null;
  score: number | null;
  hasAttempt: boolean;
  startedAt: string | null;
}> {
  const rows: Array<{
    key: string;
    taskId: string;
    runId: string | null;
    status: string | null;
    score: number | null;
    hasAttempt: boolean;
    startedAt: string | null;
  }> = [];
  for (const ref of suite.task_refs || []) {
    const taskId = (ref.task_id || "").trim();
    if (!taskId) continue;
    const ids =
      Array.isArray(ref.attempt_run_ids) && ref.attempt_run_ids.length
        ? ref.attempt_run_ids.filter((id): id is string => Boolean(id))
        : ref.run_id
          ? [ref.run_id]
          : [];
    if (ids.length === 0) {
      rows.push({
        key: `${suite.suite_run_id}:${taskId}:none`,
        taskId,
        runId: null,
        status: ref.status ?? null,
        score: ref.score ?? null,
        hasAttempt: false,
        startedAt: jobStartedAt(ref, null),
      });
      continue;
    }
    for (const runId of ids) {
      rows.push({
        key: `${suite.suite_run_id}:${taskId}:${runId}`,
        taskId,
        runId,
        status: ref.status ?? null,
        score: ref.score ?? null,
        hasAttempt: Boolean(ref.has_attempt_content) && Boolean(runId),
        startedAt: jobStartedAt(ref, runId),
      });
    }
  }
  return rows;
}

export function SuiteJobsList({
  suite,
  datasetId,
}: {
  suite: SuiteRow;
  datasetId: string;
}) {
  const navigate = useNavigate();
  const rows = useMemo(() => suiteJobRows(suite), [suite]);
  const [query, setQuery] = useState("");
  const [clocks, setClocks] = useState<Record<string, AttemptClock>>({});
  const [jobColumns, setJobColumns] = useTableColumns(
    "ageval.hub.columns.suite-jobs.v3",
    JOB_OPTIONAL_IDS,
    JOB_OPTIONAL_DEFAULT,
  );
  const showAttempt = jobColumns.includes("attempt");
  const showStarted = jobColumns.includes("started");
  const showDuration = jobColumns.includes("duration");

  useEffect(() => {
    const ids = [
      ...new Set(
        rows
          .map((row) => row.runId)
          .filter((id): id is string => Boolean(id)),
      ),
    ];
    if (!ids.length) {
      setClocks({});
      return;
    }
    let cancelled = false;
    const token = getToken();
    const next: Record<string, AttemptClock> = {};
    async function run() {
      let cursor = 0;
      async function worker() {
        while (cursor < ids.length) {
          const id = ids[cursor];
          cursor += 1;
          if (!id) continue;
          try {
            next[id] = await readAttemptClock(id, token);
          } catch {
            next[id] = { started: null, duration: null };
          }
        }
      }
      await Promise.all(
        Array.from({ length: Math.min(8, ids.length) }, () => worker()),
      );
      if (!cancelled) setClocks(next);
    }
    void run();
    return () => {
      cancelled = true;
    };
  }, [rows]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((row) => {
      const clock = row.runId ? clocks[row.runId] : undefined;
      const started = clock?.started || row.startedAt;
      const hay = [
        row.taskId,
        row.status || "",
        row.runId || "",
        row.score == null ? "" : formatScore(row.score),
        started ? formatDay(started) : "",
        clock?.duration || "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [query, rows, clocks]);

  if (rows.length === 0) {
    return (
      <p className="text-sm text-mute">
        No task results on this suite. Upload with{" "}
        <code className="font-mono">ageval results upload-suite</code>.
      </p>
    );
  }

  const headers = [
    "Task",
    "Status",
    "Score",
    ...(showAttempt ? ["Attempt"] : []),
    ...(showStarted ? ["Started"] : []),
    ...(showDuration ? ["Duration"] : []),
  ];

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search jobs…"
          aria-label="Search jobs"
          className="min-w-0 w-full max-w-sm focus-visible:border-hairline"
        />
        <TableColumnPicker
          className="ml-auto"
          options={JOB_OPTIONAL_COLUMNS}
          value={jobColumns}
          onChange={setJobColumns}
          ariaLabel="Optional job columns"
        />
      </div>
      {filtered.length === 0 ? (
        <p className="text-sm text-mute">No matching jobs</p>
      ) : (
        <ScrollTable
          className="max-h-[min(70vh,40rem)]"
          headers={headers}
          rows={filtered.map((j) => {
            const href =
              j.hasAttempt && j.runId
                ? `/datasets/${encodeDatasetId(datasetId)}/tasks/${encodeURIComponent(j.taskId)}/attempts/${encodeURIComponent(j.runId)}`
                : null;
            const cells = [
              <span key="t">{j.taskId}</span>,
              j.status || "-",
              <ScoreRing key="score" value={j.score}>
                {formatScore(j.score)}
              </ScoreRing>,
            ];
            if (showAttempt) {
              cells.push(
                j.runId ? (
                  <span key="r">
                    {shortSuiteId(j.runId)}
                    {!href ? (
                      <span className="ml-2 font-sans text-[11px] text-mute">
                        summary only
                      </span>
                    ) : null}
                  </span>
                ) : (
                  "-"
                ),
              );
            }
            const clock = j.runId ? clocks[j.runId] : undefined;
            const started = clock?.started || j.startedAt;
            if (showStarted) {
              cells.push(
                <span key="started" className="tabular-nums">
                  {started ? formatDay(started) : "-"}
                </span>,
              );
            }
            if (showDuration) {
              cells.push(
                <span key="duration" className="tabular-nums">
                  {clock?.duration || "-"}
                </span>,
              );
            }
            return {
              key: j.key,
              onClick: href ? () => navigate(href) : undefined,
              muted: !href,
              cells,
            };
          })}
        />
      )}
    </div>
  );
}
