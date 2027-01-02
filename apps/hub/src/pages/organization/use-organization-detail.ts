import { useCallback, useEffect, useMemo, useState } from "react";

import {
  getOrg,
  latestPackageByDataset,
  listOrgInviteKeys,
  listOrgMembers,
  listPackages,
  listSuites,
  RegistryHttpError,
  type OrgInviteKey,
  type OrgMember,
  type OrgRow,
  type PackageRelease,
  type SuiteRow,
} from "@/lib/api";

/** Active keys only; revoked rows are dropped from the UI list. */
export function activeInviteKeys(keys: OrgInviteKey[]): OrgInviteKey[] {
  return keys.filter((k) => !k.revoked_at);
}

export function useOrganizationDetail(orgId: string, token: string | null) {
  const [org, setOrg] = useState<OrgRow | null>(null);
  const [members, setMembers] = useState<OrgMember[]>([]);
  const [datasets, setDatasets] = useState<PackageRelease[]>([]);
  const [plugins, setPlugins] = useState<PackageRelease[]>([]);
  const [agents, setAgents] = useState<PackageRelease[]>([]);
  const [sharedSuites, setSharedSuites] = useState<SuiteRow[]>([]);
  const [inviteKeys, setInviteKeys] = useState<OrgInviteKey[]>([]);
  const [inviteLoadError, setInviteLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!orgId || !token) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);

    (async () => {
      try {
        const [
          orgRow,
          memberRows,
          datasetRows,
          pluginRows,
          agentRows,
          sharedSuiteRows,
        ] = await Promise.all([
          getOrg(orgId, token),
          listOrgMembers(orgId, token),
          listPackages(token, { packageKind: "dataset" }),
          listPackages(token, { packageKind: "plugin" }),
          listPackages(token, { packageKind: "agent" }),
          listSuites(null, token, { sharedOrg: orgId }).catch(
            () => [] as SuiteRow[],
          ),
        ]);
        if (cancelled) return;
        setOrg(orgRow);
        setMembers(memberRows);
        const inOrg = (rows: PackageRelease[]) =>
          latestPackageByDataset(rows).filter((p) => p.org_id === orgId);
        setDatasets(inOrg(datasetRows));
        setPlugins(inOrg(pluginRows));
        setAgents(inOrg(agentRows));
        setSharedSuites(sharedSuiteRows);
        setError(null);

        // Invite keys: owner-only; ignore 403 for non-owners.
        if ((orgRow.role || "").toLowerCase() === "owner") {
          try {
            const keys = await listOrgInviteKeys(orgId, token);
            if (!cancelled) {
              setInviteKeys(activeInviteKeys(keys));
              setInviteLoadError(null);
            }
          } catch (err: unknown) {
            if (!cancelled) {
              setInviteKeys([]);
              if (err instanceof RegistryHttpError && err.status !== 403) {
                setInviteLoadError(`${err.code}: ${err.message}`);
              }
            }
          }
        } else if (!cancelled) {
          setInviteKeys([]);
        }
      } catch (err: unknown) {
        if (cancelled) return;
        if (err instanceof RegistryHttpError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
        setOrg(null);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [orgId, token]);

  const refreshOrgAndMembers = useCallback(async () => {
    if (!token) return;
    const [orgRow, memberRows] = await Promise.all([
      getOrg(orgId, token),
      listOrgMembers(orgId, token),
    ]);
    setOrg(orgRow);
    setMembers(memberRows);
  }, [orgId, token]);

  const ownerCount = useMemo(
    () => members.filter((m) => m.role === "owner").length,
    [members],
  );

  const orderedMembers = useMemo(
    () =>
      [...members].sort((a, b) => {
        const ar = a.role === "owner" ? 0 : 1;
        const br = b.role === "owner" ? 0 : 1;
        if (ar !== br) return ar - br;
        return a.user_id.localeCompare(b.user_id);
      }),
    [members],
  );

  return {
    org,
    setOrg,
    members,
    orderedMembers,
    ownerCount,
    datasets,
    plugins,
    agents,
    sharedSuites,
    inviteKeys,
    setInviteKeys,
    inviteLoadError,
    error,
    loading,
    refreshOrgAndMembers,
  };
}
