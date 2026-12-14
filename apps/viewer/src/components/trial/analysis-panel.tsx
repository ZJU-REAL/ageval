import { HackBody, ReviewBody } from "./analysis-findings";
import {
  analysisKind,
  analyzerTitle,
  isRecord,
  type AnalysisReport,
} from "./analysis-helpers";
import { StatsBody } from "./analysis-stats";

export function AnalysisPanel({ reports }: { reports: AnalysisReport[] }) {
  return (
    <div className="space-y-3">
      {reports.map((item) => (
        <AnalysisArticle key={item.analyzer} item={item} />
      ))}
    </div>
  );
}

function AnalysisArticle({ item }: { item: AnalysisReport }) {
  const kind = analysisKind(item);
  if (kind === "hack") {
    return (
      <article className="blob-panel overflow-hidden">
        <HackBody report={item.report ?? {}} />
      </article>
    );
  }
  if (kind === "review") {
    return (
      <article className="blob-panel overflow-hidden">
        <ReviewBody
          findings={Array.isArray(item.report?.findings) ? item.report.findings : []}
        />
      </article>
    );
  }
  return (
    <article className="blob-panel space-y-2 p-4">
      <h3 className="font-serif text-[16px] font-bold tracking-[-0.02em] text-ink">{analyzerTitle(item.analyzer)}</h3>
      <AnalysisBody item={item} />
    </article>
  );
}

function AnalysisBody({ item }: { item: AnalysisReport }) {
  if (item.note || !item.report) {
    return <p className="text-sm text-mute">{item.note || "report.json could not be read"}</p>;
  }
  const report = item.report;
  if (isRecord(report.metrics)) {
    return <StatsBody metrics={report.metrics} />;
  }
  return (
    <pre className="overflow-x-auto font-mono text-xs text-body">
      {JSON.stringify(report, null, 2)}
    </pre>
  );
}
