import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Building2, Plus } from "lucide-react";

import { OfficialMark } from "@/components/official-mark";
import { PageHead } from "@/components/page-head";
import { SignInButton } from "@/components/sign-in-button";
import {
  latestPackageByDataset,
  listOrgs,
  listPackages,
  RegistryHttpError,
  type OrgRow,
  type PackageRelease,
} from "@/lib/api";
import { getToken } from "@/lib/auth";
import {
  EmptyState,
  LoadingState,
} from "@ageval/shared/components/empty-state";
import { HoverTip } from "@ageval/shared/components/hover-tip";
import {
  sortRows,
  useTableSort,
} from "@ageval/shared/components/sortable-head";
import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";

import {
  CreateOrgDialog,
  JoinOrgDialog,
} from "./organization/org-list-dialogs";

const ORG_OPTIONAL_COLUMNS = [
  { id: "org_id", label: "ID" },
  { id: "datasets", label: "Datasets" },
  { id: "plugins", label: "Plugins" },
  { id: "agents", label: "Agents" },
] as const;
const ORG_OPTIONAL_IDS = ORG_OPTIONAL_COLUMNS.map((col) => col.id);
const ORG_OPTIONAL_DEFAULT: typeof ORG_OPTIONAL_IDS = [
  "datasets",
  "plugins",
  "agents",
];

function countByOrg(rows: PackageRelease[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const row of latestPackageByDataset(rows)) {
    if (!row.org_id) continue;
    counts.set(row.org_id, (counts.get(row.org_id) ?? 0) + 1);
  }
  return counts;
}

export function OrganizationsPage() {
  const navigate = useNavigate();
  const token = getToken();
  const [orgs, setOrgs] = useState<OrgRow[]>([]);
  const [datasets, setDatasets] = useState<PackageRelease[]>([]);
  const [plugins, setPlugins] = useState<PackageRelease[]>([]);
  const [agents, setAgents] = useState<PackageRelease[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [reloadTick, setReloadTick] = useState(0);
  const [query, setQuery] = useState("");
  const [columns, setColumns] = useTableColumns(
    "ageval.hub.columns.organizations",
    ORG_OPTIONAL_IDS,
    ORG_OPTIONAL_DEFAULT,
  );
  const sort = useTableSort();

  const [joinOpen, setJoinOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);

  useEffect(() => {
    if (!token) {
      setLoading(false);
      setOrgs([]);
      return;
    }
    let cancelled = false;
    setLoading(true);
    Promise.all([
      listOrgs(token),
      listPackages(token, { packageKind: "dataset" }),
      listPackages(token, { packageKind: "plugin" }),
      listPackages(token, { packageKind: "agent" }),
    ])
      .then(([orgRows, datasetRows, pluginRows, agentRows]) => {
        if (cancelled) return;
        setOrgs(orgRows);
        setDatasets(datasetRows);
        setPlugins(pluginRows);
        setAgents(agentRows);
        setError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
        setOrgs([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, reloadTick]);

  const datasetCountByOrg = useMemo(() => countByOrg(datasets), [datasets]);
  const pluginCountByOrg = useMemo(() => countByOrg(plugins), [plugins]);
  const agentCountByOrg = useMemo(() => countByOrg(agents), [agents]);

  useEffect(() => {
    if (
      sort.sortKey === "org_id" ||
      sort.sortKey === "datasets" ||
      sort.sortKey === "plugins" ||
      sort.sortKey === "agents"
    ) {
      if (!columns.includes(sort.sortKey)) {
        sort.setSortKey(null);
        sort.setSortDir(null);
      }
    }
  }, [columns, sort.sortKey, sort.setSortKey, sort.setSortDir]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matched = !q
      ? orgs
      : orgs.filter(
          (o) =>
            o.org_id.toLowerCase().includes(q) ||
            (o.display_name || "").toLowerCase().includes(q) ||
            (o.name || "").toLowerCase().includes(q),
        );
    return sortRows(matched, sort.sortKey, sort.sortDir, (org, key) => {
      switch (key) {
        case "name":
          return org.display_name || org.name || org.org_id;
        case "org_id":
          return org.org_id;
        case "role":
          return org.role || "";
        case "datasets":
          return datasetCountByOrg.get(org.org_id) ?? 0;
        case "plugins":
          return pluginCountByOrg.get(org.org_id) ?? 0;
        case "agents":
          return agentCountByOrg.get(org.org_id) ?? 0;
        default:
          return null;
      }
    });
  }, [
    orgs,
    query,
    sort.sortKey,
    sort.sortDir,
    datasetCountByOrg,
    pluginCountByOrg,
    agentCountByOrg,
  ]);

  return (
    <>
      <PageHead
        title="Organizations"
        sub="Organizations you belong to. Packages are published under an org."
      />

      {!token ? (
        <EmptyState
          icon={Building2}
          glyph="orgs"
          title="Sign in to see org packages"
          action={<SignInButton />}
        />
      ) : loading ? (
        <LoadingState label="Loading organizations" />
      ) : error ? (
        <div className="blob-panel p-4 text-sm">
          <p className="text-error font-medium">Could not load organizations</p>
          <p className="mt-1 text-xs text-body">{error}</p>
        </div>
      ) : (
        <>
          <div className="mb-3 flex w-full items-center gap-2">
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search your organizations…"
              aria-label="Search organizations"
              className="flex-1 min-w-0 focus-visible:border-hairline"
            />
            <TableColumnPicker
              options={ORG_OPTIONAL_COLUMNS}
              value={columns}
              onChange={setColumns}
              ariaLabel="Optional organization columns"
            />
            <HoverTip content="Join with invite key">
              <Button
                type="button"
                variant="outline"
                size="icon"
                className="shrink-0"
                aria-label="Join organization with invite key"
                onClick={() => setJoinOpen(true)}
              >
                <Plus className="h-4 w-4" />
              </Button>
            </HoverTip>
            <Button
              type="button"
              size="sm"
              className="shrink-0"
              onClick={() => setCreateOpen(true)}
            >
              New org
            </Button>
          </div>
          {filtered.length === 0 ? (
            query.trim() ? (
              <EmptyState
                icon={Building2}
                glyph="orgs"
                title="No matches"
                action={
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setQuery("")}
                  >
                    Clear search
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={Building2}
                glyph="orgs"
                title="No organizations"
                caption="Create one, or join with an invite key."
              />
            )
          ) : (
            <div className="blob-panel overflow-hidden">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>{sort.head("name", "Organization")}</TableHead>
                    {columns.includes("org_id") ? (
                      <TableHead>{sort.head("org_id", "ID")}</TableHead>
                    ) : null}
                    <TableHead>{sort.head("role", "Role")}</TableHead>
                    {columns.includes("datasets") ? (
                      <TableHead className="tabular-nums">
                        {sort.head("datasets", "Datasets")}
                      </TableHead>
                    ) : null}
                    {columns.includes("plugins") ? (
                      <TableHead className="tabular-nums">
                        {sort.head("plugins", "Plugins")}
                      </TableHead>
                    ) : null}
                    {columns.includes("agents") ? (
                      <TableHead className="tabular-nums">
                        {sort.head("agents", "Agents")}
                      </TableHead>
                    ) : null}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filtered.map((org) => (
                    <TableRow
                      key={org.org_id}
                      className="cursor-pointer"
                      onClick={() =>
                        navigate(
                          `/organizations/${encodeURIComponent(org.org_id)}`,
                        )
                      }
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          navigate(
                            `/organizations/${encodeURIComponent(org.org_id)}`,
                          );
                        }
                      }}
                      tabIndex={0}
                      role="link"
                    >
                      <TableCell className="font-medium text-ink">
                        <span className="inline-flex items-center gap-1.5 min-w-0">
                          <span className="truncate">
                            {org.display_name || org.name || org.org_id}
                          </span>
                          {org.official ? <OfficialMark kind="org" /> : null}
                        </span>
                      </TableCell>
                      {columns.includes("org_id") ? (
                        <TableCell className="text-mute">
                          @{org.org_id}
                        </TableCell>
                      ) : null}
                      <TableCell className="text-body capitalize">
                        {org.role || "-"}
                      </TableCell>
                      {columns.includes("datasets") ? (
                        <TableCell className="tabular-nums text-body">
                          {datasetCountByOrg.get(org.org_id) ?? 0}
                        </TableCell>
                      ) : null}
                      {columns.includes("plugins") ? (
                        <TableCell className="tabular-nums text-body">
                          {pluginCountByOrg.get(org.org_id) ?? 0}
                        </TableCell>
                      ) : null}
                      {columns.includes("agents") ? (
                        <TableCell className="tabular-nums text-body">
                          {agentCountByOrg.get(org.org_id) ?? 0}
                        </TableCell>
                      ) : null}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
          <p className="text-xs text-mute mt-3 tabular-nums">
            {filtered.length} organization
            {filtered.length === 1 ? "" : "s"}
          </p>
        </>
      )}

      <CreateOrgDialog
        open={createOpen}
        token={token}
        onClose={() => setCreateOpen(false)}
      />

      <JoinOrgDialog
        open={joinOpen}
        token={token}
        onClose={() => setJoinOpen(false)}
        onJoined={(orgId) => {
          setReloadTick((n) => n + 1);
          if (orgId) {
            navigate(`/organizations/${encodeURIComponent(orgId)}`);
          }
        }}
      />
    </>
  );
}
