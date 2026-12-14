import { useMemo, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";

import { DescriptionEditor } from "@/components/description-editor";
import { DisplayNameEditor } from "@/components/display-name-editor";
import { EntityMarkControl } from "@/components/entity-mark-control";
import { OfficialMark } from "@/components/official-mark";
import { OrgSecrets } from "@/components/org-secrets";
import { CatalogHead } from "@/components/page-head";
import { SignInLink } from "@/components/sign-in-button";
import {
  addOrgMember,
  dissolveOrg,
  leaveOrg,
  removeOrgMember,
  revokeOrgInviteKey,
  setOrgMemberRole,
  transferOrg,
  updateOrg,
} from "@/lib/api";
import { getGithubUser, getToken } from "@/lib/auth";
import { toastError } from "@/lib/toast-error";
import { LoadingState } from "@ageval/shared/components/empty-state";
import { ConfirmDialog } from "@ageval/shared/components/ui/confirm-dialog";
import { UnderlineTabs } from "@ageval/shared/components/underline-tabs";

import {
  AddMemberDialog,
  InviteKeyRevealDialog,
  orgDangerCopy,
  type OrgDanger,
} from "./organization/org-dialogs";
import { OrgOverviewTab } from "./organization/org-overview-tab";
import { OrgSettingsTab } from "./organization/org-settings-tab";
import { useOrganizationDetail } from "./organization/use-organization-detail";

type Tab = "overview" | "secrets" | "settings";

export function OrganizationDetailPage() {
  const { orgId: rawOrgId } = useParams();
  const orgId = rawOrgId ? decodeURIComponent(rawOrgId) : "";
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const token = getToken();

  const {
    org,
    setOrg,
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
  } = useOrganizationDetail(orgId, token);

  const canSecrets = Boolean(org?.role);
  const requestedTab = searchParams.get("tab");
  const tab: Tab =
    requestedTab === "settings"
      ? "settings"
      : requestedTab === "secrets" && canSecrets
        ? "secrets"
        : "overview";

  function setTab(next: Tab) {
    const nextParams = new URLSearchParams(searchParams);
    if (next === "overview") nextParams.delete("tab");
    else nextParams.set("tab", next);
    setSearchParams(nextParams, { replace: true });
  }

  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [revokeBusy, setRevokeBusy] = useState<string | null>(null);
  const [orgDanger, setOrgDanger] = useState<OrgDanger | null>(null);
  const [dangerBusy, setDangerBusy] = useState(false);

  const [addOpen, setAddOpen] = useState(false);
  const [addLogin, setAddLogin] = useState("");
  const [addBusy, setAddBusy] = useState(false);
  const [memberBusy, setMemberBusy] = useState<string | null>(null);

  const isOwner = (org?.role || "").toLowerCase() === "owner";
  const selfLogin = (getGithubUser() || "").toLowerCase();
  const title = useMemo(
    () => org?.display_name || org?.name || orgId,
    [org, orgId],
  );

  function closeOrgDanger() {
    if (dangerBusy || revokeBusy) return;
    setOrgDanger(null);
  }

  async function runOrgDanger() {
    if (!orgDanger || !token) return;
    try {
      if (orgDanger.kind === "leave" || orgDanger.kind === "dissolve") {
        setDangerBusy(true);
        if (orgDanger.kind === "dissolve") {
          await dissolveOrg(orgId, token);
        } else {
          await leaveOrg(orgId, token);
        }
        navigate("/organizations");
        return;
      }
      if (orgDanger.kind === "remove") {
        setDangerBusy(true);
        await removeOrgMember(orgId, orgDanger.userId, token);
        await refreshOrgAndMembers();
      } else if (orgDanger.kind === "transfer") {
        setDangerBusy(true);
        await transferOrg(orgId, orgDanger.userId, token);
        await refreshOrgAndMembers();
      } else {
        setRevokeBusy(orgDanger.keyId);
        await revokeOrgInviteKey(orgId, orgDanger.keyId, token);
        setInviteKeys((prev) =>
          prev.filter((row) => row.key_id !== orgDanger.keyId),
        );
      }
      setOrgDanger(null);
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setDangerBusy(false);
      setRevokeBusy(null);
    }
  }

  async function addMember() {
    if (!token) return;
    const login = addLogin.trim();
    if (!login) return;
    setAddBusy(true);
    try {
      await addOrgMember(orgId, login, token, "member");
      setAddLogin("");
      setAddOpen(false);
      await refreshOrgAndMembers();
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setAddBusy(false);
    }
  }

  async function changeRole(userId: string, role: "owner" | "member") {
    if (!token) return;
    setMemberBusy(`role:${userId}`);
    try {
      await setOrgMemberRole(orgId, userId, role, token);
      await refreshOrgAndMembers();
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setMemberBusy(null);
    }
  }

  if (!token) {
    return (
      <>
        <CatalogHead
          title="Organizations"
          crumbs={[
            { label: "Organizations", href: "/organizations" },
            { label: orgId || "…" },
          ]}
        />
        <div className="blob-panel p-6 text-sm">
          <p className="font-medium text-ink">Sign in required</p>
          <p className="mt-1 text-mute">
            <SignInLink /> to view this organization.
          </p>
        </div>
      </>
    );
  }

  return (
    <>
      <CatalogHead
        title="Organizations"
        crumbs={[
          { label: "Organizations", href: "/organizations" },
          { label: title },
        ]}
      />

      {loading ? (
        <LoadingState label="Loading organization" />
      ) : error ? (
        <div className="blob-panel p-4 text-sm">
          <p className="text-error font-medium">Could not load organization</p>
          <p className="mt-1 text-xs text-body">{error}</p>
        </div>
      ) : (
        <>
          <div className="mb-4">
            <div className="flex items-center gap-2">
              <EntityMarkControl
                hint={{
                  iconKey: org?.icon_key,
                  iconGithub: org?.icon_github,
                  displayName: title,
                }}
                defaultLetter={(title || orgId || "?").slice(0, 1).toUpperCase()}
                canEdit={Boolean(isOwner && org)}
                token={token}
                save={(body) => updateOrg(orgId, body, token)}
                onUpdated={(patch) =>
                  setOrg((prev) =>
                    prev
                      ? {
                          ...prev,
                          icon_key: patch.icon_key || "",
                          icon_github: patch.icon_github || "",
                        }
                      : prev,
                  )
                }
              />
              <DisplayNameEditor
                value={title}
                canEdit={isOwner}
                headingClassName="font-serif text-2xl font-bold tracking-[-0.024em] text-ink"
                afterTitle={org?.official ? <OfficialMark kind="org" /> : null}
                onSave={async (next) => {
                  const updated = await updateOrg(
                    orgId,
                    { display_name: next },
                    token,
                  );
                  setOrg(updated);
                }}
              />
            </div>
            <p className="text-xs text-mute mt-1">@{orgId}</p>
            {org ? (
              <div className="mt-3">
                <DescriptionEditor
                  value={org.description || ""}
                  canEdit={isOwner}
                  maxLength={500}
                  emptyLabel=""
                  onSave={async (next) => {
                    const updated = await updateOrg(
                      orgId,
                      { description: next },
                      token,
                    );
                    setOrg(updated);
                  }}
                />
              </div>
            ) : null}
            {org?.role ? (
              <p className="text-xs text-body mt-2 capitalize">
                Your role: {org.role}
              </p>
            ) : null}
          </div>

          <UnderlineTabs
            className="mb-6"
            ariaLabel="Organization sections"
            value={tab}
            onChange={setTab}
            items={[
              { id: "overview", label: "Overview" },
              ...(canSecrets
                ? ([{ id: "secrets" as const, label: "Secrets" }] as const)
                : []),
              { id: "settings", label: "Settings" },
            ]}
          />

          {tab === "overview" ? (
            <OrgOverviewTab
              orderedMembers={orderedMembers}
              datasets={datasets}
              plugins={plugins}
              agents={agents}
              sharedSuites={sharedSuites}
            />
          ) : tab === "secrets" && canSecrets ? (
            <OrgSecrets orgId={orgId} role={org?.role} token={token} />
          ) : (
            <OrgSettingsTab
              orgId={orgId}
              token={token}
              isOwner={isOwner}
              selfLogin={selfLogin}
              ownerCount={ownerCount}
              orderedMembers={orderedMembers}
              memberBusy={memberBusy}
              inviteKeys={inviteKeys}
              inviteLoadError={inviteLoadError}
              revokeBusy={revokeBusy}
              dangerBusy={dangerBusy}
              onOpenAddMember={() => setAddOpen(true)}
              onChangeRole={(userId, role) => void changeRole(userId, role)}
              onRequestDanger={setOrgDanger}
              onInviteKeysUpdated={setInviteKeys}
              onRevealKey={setRevealedKey}
            />
          )}
        </>
      )}

      <AddMemberDialog
        open={addOpen}
        busy={addBusy}
        login={addLogin}
        onLoginChange={setAddLogin}
        onClose={() => setAddOpen(false)}
        onSubmit={() => void addMember()}
      />

      <InviteKeyRevealDialog
        revealedKey={revealedKey}
        onClose={() => setRevealedKey(null)}
      />

      {orgDanger ? (
        <ConfirmDialog
          open
          title={orgDangerCopy(orgDanger).title}
          description={orgDangerCopy(orgDanger).description}
          confirmLabel={orgDangerCopy(orgDanger).confirmLabel}
          busy={dangerBusy || Boolean(revokeBusy)}
          onCancel={closeOrgDanger}
          onConfirm={() => void runOrgDanger()}
        />
      ) : null}
    </>
  );
}
