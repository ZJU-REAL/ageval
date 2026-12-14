import { CircleAlert, CircleCheck, CircleX } from "lucide-react";

import { cn } from "@ageval/shared/lib/utils";

import {
  DECIDED_BY_LABEL,
  HACK_CATEGORY_LABEL,
  isRecord,
  JUDGMENT_LABEL,
  RUBRIC_LABEL,
  hackDecision,
  judgmentTone,
  phraseLabel,
  type MarkTone,
} from "./analysis-helpers";

export function HackBody({ report }: { report: Record<string, unknown> }) {
  const decided = hackDecision(report);
  const stage1 = isRecord(report.stage1) ? report.stage1 : null;
  const count = stage1 && typeof stage1.suspect_count === "number" ? stage1.suspect_count : null;
  const category = typeof report.category === "string" ? report.category.trim() : "";
  const decidedBy = typeof report.decided_by === "string" ? report.decided_by.trim() : "";
  const quote = typeof report.evidence_quote === "string" ? report.evidence_quote.trim() : "";
  const facts: Array<{ label: string; value: string }> = [];
  if (category) facts.push({ label: "Category", value: phraseLabel(category, HACK_CATEGORY_LABEL) });
  if (decidedBy) facts.push({ label: "Decided by", value: phraseLabel(decidedBy, DECIDED_BY_LABEL) });
  const hasDetails = facts.length > 0 || Boolean(quote);

  return (
    <>
      <div
        className={cn(
          "flex flex-wrap items-center justify-between gap-x-4 gap-y-1 bg-thead px-4 py-2.5",
          hasDetails && "border-b border-dashed border-hairline",
        )}
      >
        <h3 className="font-serif text-[16px] font-bold tracking-[-0.02em] text-ink">Hack</h3>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span className="inline-flex items-center gap-1.5 text-sm font-medium">
            <StatusMark tone={decided.tone} />
            <span className={markTextClass(decided.tone)}>{decided.label}</span>
          </span>
          {count !== null ? (
            <span className="inline-flex items-baseline gap-1.5">
              <span className="text-sm text-mute">Suspects</span>
              <span className="text-sm font-medium tabular-nums text-ink">{count}</span>
            </span>
          ) : null}
        </div>
      </div>
      <FactRows rows={facts} separateLast={Boolean(quote)} />
      {quote ? <EvidenceQuote text={quote} /> : null}
    </>
  );
}

export function ReviewBody({ findings }: { findings: unknown[] }) {
  const rows = findings.filter(isRecord);
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-dashed border-hairline bg-thead px-4 py-2.5">
        <h3 className="font-serif text-[16px] font-bold tracking-[-0.02em] text-ink">Review</h3>
        <span className="inline-flex items-baseline gap-1.5">
          <span className="text-sm text-mute">Findings</span>
          <span className="text-sm font-medium tabular-nums text-ink">{rows.length}</span>
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="px-3 py-2.5 text-sm text-mute">No findings</p>
      ) : (
        <ul>
          {rows.map((finding, index) => (
            <ReviewRow key={`${String(finding.rubric)}-${index}`} finding={finding} />
          ))}
        </ul>
      )}
    </>
  );
}

function ReviewRow({ finding }: { finding: Record<string, unknown> }) {
  const rubric = typeof finding.rubric === "string" ? finding.rubric.trim() : "";
  const judgment = typeof finding.judgment === "string" ? finding.judgment.trim() : "";
  const summary = typeof finding.summary === "string" ? finding.summary.trim() : "";
  const quote = typeof finding.evidence_quote === "string" ? finding.evidence_quote.trim() : "";
  const tone = judgmentTone(judgment);
  return (
    <li className="border-b border-hairline px-3 py-2.5 last:border-b-0">
      <div className="flex items-start gap-3">
        <StatusMark tone={tone} className="mt-0.5" />
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 truncate text-sm font-medium text-ink">
              {rubric ? phraseLabel(rubric, RUBRIC_LABEL) : "Finding"}
            </span>
            <span
              className={cn(
                "shrink-0 text-sm font-medium",
                judgment ? markTextClass(tone) : "text-mute",
              )}
            >
              {judgment ? phraseLabel(judgment, JUDGMENT_LABEL) : "-"}
            </span>
          </div>
          {summary ? <p className="mt-1 text-sm text-body">{summary}</p> : null}
          {quote ? (
            <div className="mt-2">
              <div className="mb-1 text-sm text-mute">Quote</div>
              <QuoteText text={quote} />
            </div>
          ) : null}
        </div>
      </div>
    </li>
  );
}

function FactRows({
  rows,
  separateLast,
}: {
  rows: Array<{ label: string; value: string }>;
  separateLast: boolean;
}) {
  if (rows.length === 0) return null;
  return (
    <dl>
      {rows.map((row, index) => {
        const last = index === rows.length - 1;
        return (
          <div
            key={row.label}
            className={cn(
              "grid grid-cols-[7.5rem_minmax(0,1fr)] gap-3 px-3 py-2.5",
              (!last || separateLast) && "border-b border-hairline",
            )}
          >
            <dt className="text-sm text-mute">{row.label}</dt>
            <dd className="min-w-0 text-sm text-ink">{row.value}</dd>
          </div>
        );
      })}
    </dl>
  );
}

function EvidenceQuote({ text }: { text: string }) {
  return (
    <div className="px-3 py-2.5">
      <div className="mb-1 text-sm text-mute">Quote</div>
      <QuoteText text={text} />
    </div>
  );
}

function QuoteText({ text }: { text: string }) {
  return (
    <pre className="m-0 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-[8px] bg-code-bg p-3 font-mono text-[12px] leading-5 text-shell-plain">
      {text}
    </pre>
  );
}

function StatusMark({ tone, className }: { tone: MarkTone; className?: string }) {
  const icon = cn("h-4 w-4 shrink-0", className);
  if (tone === "bad") {
    return <CircleX className={cn(icon, "text-error")} aria-hidden />;
  }
  if (tone === "warn") {
    return <CircleAlert className={cn(icon, "text-warning")} aria-hidden />;
  }
  if (tone === "none") {
    return <span className={cn("inline-block h-4 w-4 shrink-0", className)} aria-hidden />;
  }
  return <CircleCheck className={cn(icon, "text-nav-home")} aria-hidden />;
}

function markTextClass(tone: MarkTone): string {
  if (tone === "bad") return "text-error";
  if (tone === "warn") return "text-warning";
  return "text-ink";
}
