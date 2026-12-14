import { Link, useNavigate } from "react-router-dom";

import { CatalogCardGrid } from "@/components/catalog-card";
import {
  encodeDatasetId,
  packageDisplayTitle,
  type OrgMember,
  type PackageRelease,
  type SuiteRow,
} from "@/lib/api";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { INTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { datasetRef, formatDate } from "@ageval/shared/lib/utils";

export function OrgOverviewTab({
  orderedMembers,
  datasets,
  plugins,
  agents,
  sharedSuites,
}: {
  orderedMembers: OrgMember[];
  datasets: PackageRelease[];
  plugins: PackageRelease[];
  agents: PackageRelease[];
  sharedSuites: SuiteRow[];
}) {
  const navigate = useNavigate();

  return (
    <div className="space-y-8">
      <section>
        <h2 className="text-sm font-medium text-ink mb-2">Members</h2>
        {orderedMembers.length === 0 ? (
          <p className="text-sm text-mute">No members listed.</p>
        ) : (
          <div className="blob-panel overflow-hidden">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Member</TableHead>
                  <TableHead>Role</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {orderedMembers.map((m) => {
                  const avatar =
                    m.avatar_url ||
                    `https://github.com/${encodeURIComponent(m.user_id)}.png?size=64`;
                  const memberTitle = m.display_name || m.user_id;
                  const href = `/users/${encodeURIComponent(m.user_id)}`;
                  return (
                    <TableRow
                      key={m.user_id}
                      className="cursor-pointer"
                      onClick={() => navigate(href)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          navigate(href);
                        }
                      }}
                      tabIndex={0}
                      role="link"
                    >
                      <TableCell>
                        <div className="flex items-center gap-3 min-w-0">
                          <img
                            src={avatar}
                            alt=""
                            width={36}
                            height={36}
                            className="h-9 w-9 rounded-full bg-canvas-soft shrink-0 object-cover shadow-[var(--viewer-shadow-pop)]"
                            loading="lazy"
                          />
                          <div className="min-w-0 leading-tight">
                            <div className="text-sm font-medium text-ink truncate">
                              {memberTitle}
                            </div>
                            <div className="text-xs text-mute truncate">
                              @{m.user_id}
                            </div>
                          </div>
                        </div>
                      </TableCell>
                      <TableCell className="capitalize text-body">
                        {m.role}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <section>
        <h2 className="text-sm font-medium text-ink mb-2">Datasets</h2>
        {datasets.length === 0 ? (
          <div className="rounded-[7px] border border-dashed border-hairline bg-card/60 p-6 text-sm text-mute">
            No datasets published under this org yet.
          </div>
        ) : (
          <div className="blob-panel overflow-hidden">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Dataset</TableHead>
                  <TableHead>Version</TableHead>
                  <TableHead>Visibility</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {datasets.map((d) => {
                  const href = `/datasets/${encodeDatasetId(d.dataset_id)}`;
                  return (
                    <TableRow
                      key={d.dataset_id}
                      className="cursor-pointer"
                      onClick={() => navigate(href)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          navigate(href);
                        }
                      }}
                      tabIndex={0}
                      role="link"
                    >
                      <TableCell className="font-medium">
                        {packageDisplayTitle(d.dataset_id, d.display_name)}
                      </TableCell>
                      <TableCell className="text-body">{d.version}</TableCell>
                      <TableCell className="text-body">
                        {d.visibility}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <section>
        <h2 className="text-sm font-medium text-ink mb-2">Plugins</h2>
        {plugins.length === 0 ? (
          <div className="rounded-[7px] border border-dashed border-hairline bg-card/60 p-6 text-sm text-mute">
            No plugins published under this org yet.
          </div>
        ) : (
          <CatalogCardGrid
            kind="plugin"
            rows={plugins}
            onOpen={(id) => navigate(`/plugins/${encodeDatasetId(id)}`)}
          />
        )}
      </section>

      <section>
        <h2 className="text-sm font-medium text-ink mb-2">Agents</h2>
        {agents.length === 0 ? (
          <div className="rounded-[7px] border border-dashed border-hairline bg-card/60 p-6 text-sm text-mute">
            No agents published under this org yet.
          </div>
        ) : (
          <CatalogCardGrid
            kind="agent"
            rows={agents}
            onOpen={(id) => navigate(`/agents/${encodeDatasetId(id)}`)}
          />
        )}
      </section>

      <section>
        <h2 className="text-sm font-medium text-ink mb-2">Shared results</h2>
        <p className="text-xs text-mute mb-2">
          Suite results explicitly shared with this organization (visible to
          you).
        </p>
        {sharedSuites.length === 0 ? (
          <div className="rounded-[7px] border border-dashed border-hairline bg-card/60 p-6 text-sm text-mute">
            No suite results have been shared with this organization yet.
          </div>
        ) : (
          <div className="blob-panel overflow-hidden">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Suite</TableHead>
                  <TableHead>Dataset</TableHead>
                  <TableHead>By</TableHead>
                  <TableHead>Updated</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {sharedSuites.map((s) => (
                  <TableRow
                    key={s.suite_run_id}
                    className={s.dataset_id ? "cursor-pointer" : undefined}
                    onClick={() => {
                      if (!s.dataset_id) return;
                      navigate(
                        `/datasets/${encodeDatasetId(s.dataset_id)}/suites/${encodeURIComponent(s.suite_run_id)}`,
                      );
                    }}
                  >
                    <TableCell>{s.suite_run_id}</TableCell>
                    <TableCell className="text-body">
                      {s.dataset_id ? (
                        <Link
                          to={`/datasets/${encodeDatasetId(s.dataset_id)}`}
                          className={INTERNAL_LINK_CLASS}
                        >
                          {datasetRef(s.dataset_id, s.dataset_version) || "-"}
                        </Link>
                      ) : (
                        "-"
                      )}
                    </TableCell>
                    <TableCell className="text-mute">
                      {s.uploaded_by ? `@${s.uploaded_by}` : "-"}
                    </TableCell>
                    <TableCell className="text-mute">
                      {typeof s.created_at === "number"
                        ? formatDate(
                            new Date(s.created_at * 1000).toISOString(),
                          )
                        : typeof s.created_at === "string"
                          ? formatDate(s.created_at)
                          : "-"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
    </div>
  );
}
