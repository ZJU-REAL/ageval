import { Bot, Puzzle, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { BrandMark } from "@ageval/shared/components/brand-mark";
import {
  CatalogWaterfallCard,
  CatalogWaterfallGrid,
} from "@ageval/shared/components/catalog-waterfall";
import { EmptyState, LoadingState } from "@ageval/shared/components/empty-state";
import { metaChipClass } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import {
  resolveEntityMark,
  resolveMechanismMark,
} from "@ageval/shared/lib/brand-marks";
import { cn } from "@ageval/shared/lib/utils";
import { Shell } from "@/components/layout";
import { StickyChrome } from "@/components/sticky-chrome";
import { fetchAgents, fetchPlugins, type CatalogItem } from "@/lib/api";
import { useDocumentTitle } from "@/lib/document-title";
import { catalogPath } from "@/lib/routes";

function plainDescription(text: string | null | undefined): string {
  return (text || "").replace(/\s+/g, " ").trim();
}

function sourceLabel(source: string): string {
  if (source === "builtin") return "Built in";
  if (source === "installed") return "Installed";
  return source;
}

function catalogItemMark(row: CatalogItem) {
  const key = resolveMechanismMark(row.id) || resolveMechanismMark(row.label);
  return resolveEntityMark({
    iconKey: key,
    displayName: row.label || row.id,
    packageId: row.id,
    builtin: row.source === "builtin",
  });
}

function CatalogGridPage({
  title,
  kind,
  load,
}: {
  title: string;
  kind: "plugins" | "agents";
  load: () => Promise<{ items: CatalogItem[] }>;
}) {
  const navigate = useNavigate();
  const [rows, setRows] = useState<CatalogItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [source, setSource] = useState("all");
  const icon = kind === "plugins" ? Puzzle : Bot;
  const singular = kind === "plugins" ? "plugin" : "agent";
  useDocumentTitle(title);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    load()
      .then((data) => {
        if (cancelled) return;
        setRows(data.items || []);
        setError(null);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [load]);

  const filtered = useMemo(() => {
    const query = q.trim().toLowerCase();
    return rows.filter((row) => {
      if (source !== "all" && row.source !== source) return false;
      if (!query) return true;
      const hay = [row.label, row.id, row.description, sourceLabel(row.source)]
        .join(" ")
        .toLowerCase();
      return hay.includes(query);
    });
  }, [q, rows, source]);

  return (
    <Shell>
      <div className="flex flex-1 flex-col">
        <StickyChrome>
          <div className="flex h-10 flex-wrap items-center gap-2">
            <div className="relative h-10 min-w-0 w-full max-w-sm">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-mute" />
              <Input
                value={q}
                onChange={(event) => setQ(event.target.value)}
                placeholder={`Search ${title.toLowerCase()}`}
                className="h-10 pl-9 focus-visible:border-hairline"
                aria-label={`Search ${title.toLowerCase()}`}
              />
            </div>
            <Select value={source} onValueChange={setSource}>
              <SelectTrigger aria-label="Filter source" className="h-10">
                <SelectValue placeholder="All sources" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All sources</SelectItem>
                <SelectItem value="builtin">Built in</SelectItem>
                <SelectItem value="installed">Installed</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </StickyChrome>
        {loading ? (
          <LoadingState label={`Loading ${title.toLowerCase()}`} />
        ) : error ? (
          <EmptyState icon={icon} title={`Could not load ${title.toLowerCase()}`} caption={error} />
        ) : filtered.length === 0 ? (
          <EmptyState icon={icon} title="No matches" caption="Try another name." />
        ) : (
          <>
            <CatalogWaterfallGrid>
              {filtered.map((row, index) => {
                const builtin = row.source === "builtin";
                const desc = plainDescription(row.description);
                return (
                  <CatalogWaterfallCard
                    key={`${row.source}:${row.id}:${row.version}`}
                    index={index}
                    title={row.label || row.id}
                    mark={<BrandMark mark={catalogItemMark(row)} size={24} />}
                    description={desc || null}
                    fallbackDescription={`ageval.${singular}/1 package`}
                    footerLeft={
                      <span
                        className={cn(
                          metaChipClass,
                          builtin && "border-link/35 bg-link-soft text-link",
                        )}
                      >
                        {sourceLabel(row.source)}
                      </span>
                    }
                    footerRight={
                      <span className="shrink-0 font-mono text-[11px] leading-none tabular-nums text-mute">
                        {row.version ? `v${row.version}` : row.id}
                      </span>
                    }
                    onOpen={() =>
                      navigate(catalogPath(kind, row.source, row.id, row.version))
                    }
                  />
                );
              })}
            </CatalogWaterfallGrid>
            <p className="mt-3 font-mono text-xs text-mute tabular-nums">
              {filtered.length} {singular}
              {filtered.length === 1 ? "" : "s"}
            </p>
          </>
        )}
      </div>
    </Shell>
  );
}

export function PluginsPage() {
  return <CatalogGridPage title="Plugins" kind="plugins" load={fetchPlugins} />;
}

export function AgentsPage() {
  return <CatalogGridPage title="Agents" kind="agents" load={fetchAgents} />;
}
