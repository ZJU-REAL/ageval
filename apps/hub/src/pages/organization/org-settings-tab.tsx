import { useState } from "react";
import { Plus } from "lucide-react";

import {
  createOrgInviteKey,
  listOrgInviteKeys,
  type OrgInviteKey,
  type OrgMember,
} from "@/lib/api";
import { toastError } from "@/lib/toast-error";
import {
  DisabledTip,
  HoverTip,
  TruncateTip,
} from "@ageval/shared/components/hover-tip";
import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { formatDate } from "@ageval/shared/lib/utils";

import type { OrgDanger } from "./org-dialogs";
import { activeInviteKeys } from "./use-organization-detail";

export function OrgSettingsTab({
  orgId,
  token,
  isOwner,
  selfLogin,
  ownerCount,
  orderedMembers,
  memberBusy,
  inviteKeys,
  inviteLoadError,
  revokeBusy,
  dangerBusy,
  onOpenAddMember,
  onChangeRole,
  onRequestDanger,
  onInviteKeysUpdated,
  onRevealKey,
}: {
  orgId: string;
  token: string;
  isOwner: boolean;
  selfLogin: string;
  ownerCount: number;
  orderedMembers: OrgMember[];
  memberBusy: string | null;
  inviteKeys: OrgInviteKey[];
  inviteLoadError: string | null;
  revokeBusy: string | null;
  dangerBusy: boolean;
  onOpenAddMember: () => void;
  onChangeRole: (userId: string, role: "owner" | "member") => void;
  onRequestDanger: (action: OrgDanger) => void;
  onInviteKeysUpdated: (keys: OrgInviteKey[]) => void;
  onRevealKey: (fullKey: string) => void;
}) {
  const [maxUses, setMaxUses] = useState("");
  const [expiresDays, setExpiresDays] = useState("7");
  const [createBusy, setCreateBusy] = useState(false);

  async function handleCreateInviteKey() {
    setCreateBusy(true);
    try {
      const body: { max_uses?: number; expires_in_days?: number } = {};
      const mu = maxUses.trim();
      if (mu) {
        const n = Number(mu);
        if (!Number.isFinite(n) || n < 1) {
          throw new Error("max uses must be >= 1");
        }
        body.max_uses = Math.floor(n);
      }
      const ed = expiresDays.trim();
      if (ed && Number(ed) > 0) {
        body.expires_in_days = Number(ed);
      }
      const created = await createOrgInviteKey(orgId, body, token);
      const full = (created.invite_key || "").trim();
      if (!full) {
        throw new Error("create response missing invite_key");
      }
      onRevealKey(full);
      const keys = activeInviteKeys(await listOrgInviteKeys(orgId, token));
      onInviteKeysUpdated(keys);
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setCreateBusy(false);
    }
  }

  return (
    <div className="space-y-8">
      {isOwner ? (
        <section className="space-y-4">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-medium text-ink">Members</h2>
            <HoverTip content="Add member by GitHub Id">
              <Button
                type="button"
                variant="outline"
                size="icon"
                className="shrink-0"
                aria-label="Add member by GitHub Id"
                onClick={onOpenAddMember}
              >
                <Plus className="h-4 w-4" />
              </Button>
            </HoverTip>
          </div>
          {orderedMembers.length === 0 ? (
            <p className="text-sm text-mute">No members listed.</p>
          ) : (
            <div className="blob-panel overflow-hidden">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Member</TableHead>
                    <TableHead className="w-36">Role</TableHead>
                    <TableHead className="w-56 text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {orderedMembers.map((m) => {
                    const isSelf = m.user_id === selfLogin;
                    const lastOwner = m.role === "owner" && ownerCount <= 1;
                    const roleBusy = memberBusy === `role:${m.user_id}`;
                    const removeKey = `remove:${m.user_id}`;
                    const transferKey = `transfer:${m.user_id}`;
                    return (
                      <TableRow key={m.user_id}>
                        <TableCell>
                          <div className="min-w-0 leading-tight">
                            <div className="font-medium text-ink truncate">
                              {m.display_name || m.user_id}
                              {isSelf ? (
                                <span className="ml-2 text-xs font-normal text-mute">
                                  you
                                </span>
                              ) : null}
                            </div>
                            <div className="text-xs text-mute truncate">
                              @{m.user_id}
                            </div>
                          </div>
                        </TableCell>
                        <TableCell>
                          <DisabledTip
                            content={
                              lastOwner && !roleBusy
                                ? "Promote another member to owner before changing the last owner's role."
                                : undefined
                            }
                          >
                            <Select
                              value={m.role === "owner" ? "owner" : "member"}
                              disabled={roleBusy || lastOwner}
                              onValueChange={(next) => {
                                if (next !== "owner" && next !== "member") {
                                  return;
                                }
                                if (next === m.role) return;
                                onChangeRole(m.user_id, next);
                              }}
                            >
                              <SelectTrigger
                                aria-label={`Role for ${m.user_id}`}
                                className="h-8 min-w-[7rem] w-auto"
                              >
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent className="w-max min-w-0">
                                <SelectItem value="owner">owner</SelectItem>
                                <SelectItem value="member">member</SelectItem>
                              </SelectContent>
                            </Select>
                          </DisabledTip>
                        </TableCell>
                        <TableCell className="overflow-visible text-right">
                          <div className="flex justify-end gap-2">
                            {!isSelf ? (
                              <Button
                                type="button"
                                variant="dangerOutline"
                                size="sm"
                                disabled={memberBusy === transferKey}
                                onClick={() =>
                                  onRequestDanger({
                                    kind: "transfer",
                                    userId: m.user_id,
                                  })
                                }
                              >
                                Transfer
                              </Button>
                            ) : null}
                            <DisabledTip
                              content={
                                lastOwner
                                  ? "Promote another owner first; this is the only owner."
                                  : undefined
                              }
                            >
                              <Button
                                type="button"
                                variant="dangerOutline"
                                size="sm"
                                disabled={
                                  lastOwner || memberBusy === removeKey
                                }
                                onClick={() =>
                                  onRequestDanger({
                                    kind: "remove",
                                    userId: m.user_id,
                                  })
                                }
                              >
                                Remove
                              </Button>
                            </DisabledTip>
                          </div>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )}
        </section>
      ) : null}

      {isOwner ? (
        <section className="space-y-4">
          <h2 className="text-sm font-medium text-ink">Invite keys</h2>

          <div className="flex flex-wrap items-end gap-3">
            <div className="w-full sm:w-40">
              <label className="text-sm font-medium text-ink">Max uses</label>
              <Input
                type="number"
                min={1}
                placeholder="Unlimited"
                value={maxUses}
                onChange={(e) => setMaxUses(e.target.value)}
                className="mt-1.5"
                disabled={createBusy}
              />
            </div>
            <div className="w-full sm:w-40">
              <label className="text-sm font-medium text-ink">
                Expires (days)
              </label>
              <Input
                type="number"
                min={0}
                step="any"
                placeholder="7"
                value={expiresDays}
                onChange={(e) => setExpiresDays(e.target.value)}
                className="mt-1.5"
                disabled={createBusy}
              />
            </div>
            <p className="text-xs text-mute pb-2 flex-1 min-w-0">
              Empty max uses = unlimited · 0 days = no expiry
            </p>
            <Button
              type="button"
              className="shrink-0"
              disabled={createBusy}
              onClick={() => void handleCreateInviteKey()}
            >
              {createBusy ? "Creating…" : "Create key"}
            </Button>
          </div>

          {inviteLoadError ? (
            <p className="text-sm text-error">{inviteLoadError}</p>
          ) : null}

          {inviteKeys.length === 0 ? (
            <div className="rounded-[7px] border border-dashed border-hairline bg-card/60 p-8 text-sm text-mute">
              No invite keys yet. Create one to reveal the secret once.
            </div>
          ) : (
            <div className="blob-panel overflow-hidden">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Key</TableHead>
                    <TableHead>Uses</TableHead>
                    <TableHead>Expires</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="w-32 text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {inviteKeys.map((k) => {
                    const uses =
                      k.max_uses == null
                        ? `${k.use_count ?? 0} / ∞`
                        : `${k.use_count ?? 0} / ${k.max_uses}`;
                    const exp =
                      k.expires_at == null
                        ? "never"
                        : formatDate(new Date(k.expires_at * 1000).toISOString());
                    const status = k.active === false ? "inactive" : "active";
                    return (
                      <TableRow key={k.key_id}>
                        <TableCell className="max-w-[min(40rem,50vw)]">
                          <TruncateTip text={k.token_prefix} copyable />
                        </TableCell>
                        <TableCell className="tabular-nums">{uses}</TableCell>
                        <TableCell className="text-mute">{exp}</TableCell>
                        <TableCell className="capitalize text-body">
                          {status}
                        </TableCell>
                        <TableCell className="overflow-visible text-right">
                          <Button
                            type="button"
                            variant="dangerOutline"
                            size="sm"
                            disabled={revokeBusy === k.key_id}
                            onClick={() =>
                              onRequestDanger({
                                kind: "revoke",
                                keyId: k.key_id,
                              })
                            }
                          >
                            Delete
                          </Button>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )}
        </section>
      ) : (
        <section>
          <h2 className="text-sm font-medium text-ink mb-1">Invite keys</h2>
          <p className="text-sm text-mute">
            Only org owners can create and manage invite keys.
          </p>
        </section>
      )}

      <section className="pt-4 border-t border-hairline">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-sm font-medium text-ink">
              {isOwner ? "Dissolve organization" : "Leave organization"}
            </h2>
            <p className="text-sm text-mute mt-0.5">
              {isOwner
                ? "Permanently delete this org, members, and invite keys. Fails if packages are still published under it."
                : "Remove yourself from this organization. You can rejoin later with an invite key."}
            </p>
          </div>
          <Button
            type="button"
            variant="dangerOutline"
            className="shrink-0"
            disabled={dangerBusy}
            onClick={() =>
              onRequestDanger({ kind: isOwner ? "dissolve" : "leave" })
            }
          >
            {isOwner ? "Dissolve" : "Leave"}
          </Button>
        </div>
      </section>
    </div>
  );
}
