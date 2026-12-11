/** Organizations, users, members, invite keys, and org secrets APIs. */

import { requestJson } from "./client";

export type OrgRow = {
  org_id: string;
  name: string;
  display_name?: string;
  description?: string;
  is_claimable?: boolean;
  created_at?: number;
  role?: string;
  /** Upload org is on the Registry official-org allowlist. */
  official?: boolean;
  icon_key?: string;
  icon_github?: string;
};

export type OrgMember = {
  org_id: string;
  user_id: string;
  role: string;
  created_at?: number;
  /** GitHub profile display name (from login-time profile snapshot). */
  display_name?: string;
  avatar_url?: string;
  github_id?: string;
};

export type UserOfficialOrg = {
  org_id: string;
  display_name?: string;
  official: true;
};

export type UserPublic = {
  user_id: string;
  display_name?: string;
  avatar_url?: string;
  description?: string;
  official: boolean;
  official_orgs: UserOfficialOrg[];
  maintainer?: boolean;
};

export type OrgInviteKey = {
  key_id: string;
  org_id: string;
  token_prefix: string;
  created_by?: string;
  max_uses?: number | null;
  use_count?: number;
  expires_at?: number | null;
  revoked_at?: number | null;
  created_at?: number;
  active?: boolean;
  /** Full secret; create response only, omitted from list/revoke. */
  invite_key?: string;
};

export type OrgTransferResult = {
  ok: boolean;
  org_id: string;
  from: OrgMember;
  to: OrgMember;
};

export type OrgSecret = {
  secret_id: string;
  org_id: string;
  name: string;
  kind: string;
  locator: string;
  provider?: string;
  created_by: string;
  created_at: number;
};

export async function getUser(userId: string): Promise<UserPublic> {
  return requestJson(`/v1/users/${encodeURIComponent(userId)}`);
}

export async function updateUserDescription(
  userId: string,
  description: string,
  token: string | null,
): Promise<UserPublic> {
  return requestJson(`/v1/users/${encodeURIComponent(userId)}`, {
    token,
    method: "PATCH",
    body: { description },
  });
}

export async function listOrgs(token: string | null): Promise<OrgRow[]> {
  const data = await requestJson<{ items?: OrgRow[] }>("/v1/orgs", { token });
  return Array.isArray(data.items) ? data.items : [];
}

export async function createOrg(
  body: { name: string; display_name?: string; description?: string },
  token: string | null,
): Promise<OrgRow> {
  return requestJson("/v1/orgs", {
    token,
    method: "POST",
    body: {
      name: body.name,
      display_name: body.display_name || body.name,
      ...(body.description != null ? { description: body.description } : {}),
    },
  });
}

export async function getOrg(
  orgId: string,
  token: string | null,
): Promise<OrgRow> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}`, { token });
}

export async function updateOrg(
  orgId: string,
  body: {
    display_name?: string;
    description?: string;
    icon_key?: string;
    icon_github?: string;
  },
  token: string | null,
): Promise<OrgRow> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}`, {
    token,
    method: "PATCH",
    body,
  });
}

export async function listOrgMembers(
  orgId: string,
  token: string | null,
): Promise<OrgMember[]> {
  const data = await requestJson<{ items?: OrgMember[] }>(
    `/v1/orgs/${encodeURIComponent(orgId)}/members`,
    { token },
  );
  return Array.isArray(data.items) ? data.items : [];
}

export async function addOrgMember(
  orgId: string,
  userId: string,
  token: string | null,
  role: "owner" | "member" = "member",
): Promise<OrgMember> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}/members`, {
    token,
    method: "POST",
    body: { user_id: userId, role },
  });
}

export async function setOrgMemberRole(
  orgId: string,
  userId: string,
  role: "owner" | "member",
  token: string | null,
): Promise<OrgMember> {
  return requestJson(
    `/v1/orgs/${encodeURIComponent(orgId)}/members/${encodeURIComponent(userId)}`,
    { token, method: "PATCH", body: { role } },
  );
}

export async function removeOrgMember(
  orgId: string,
  userId: string,
  token: string | null,
): Promise<{ ok: boolean; org_id: string; user_id: string }> {
  return requestJson(
    `/v1/orgs/${encodeURIComponent(orgId)}/members/${encodeURIComponent(userId)}`,
    { token, method: "DELETE" },
  );
}

export async function transferOrg(
  orgId: string,
  userId: string,
  token: string | null,
): Promise<OrgTransferResult> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}/transfer`, {
    token,
    method: "POST",
    body: { user_id: userId },
  });
}

export async function joinOrgWithInvite(
  inviteKey: string,
  token: string | null,
): Promise<OrgRow & { role?: string }> {
  return requestJson("/v1/orgs/join", {
    token,
    method: "POST",
    body: { invite_key: inviteKey },
  });
}

export async function listOrgInviteKeys(
  orgId: string,
  token: string | null,
): Promise<OrgInviteKey[]> {
  const data = await requestJson<{ items?: OrgInviteKey[] }>(
    `/v1/orgs/${encodeURIComponent(orgId)}/invite-keys`,
    { token },
  );
  return Array.isArray(data.items) ? data.items : [];
}

export async function createOrgInviteKey(
  orgId: string,
  body: { max_uses?: number | null; expires_in_days?: number | null },
  token: string | null,
): Promise<OrgInviteKey> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}/invite-keys`, {
    token,
    method: "POST",
    body,
  });
}

export async function revokeOrgInviteKey(
  orgId: string,
  keyId: string,
  token: string | null,
): Promise<OrgInviteKey> {
  return requestJson(
    `/v1/orgs/${encodeURIComponent(orgId)}/invite-keys/${encodeURIComponent(keyId)}`,
    { token, method: "DELETE" },
  );
}

/** Current user leaves org (sole owner must dissolve instead). */
export async function leaveOrg(
  orgId: string,
  token: string | null,
): Promise<{ ok: boolean; org_id: string }> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}/leave`, {
    token,
    method: "POST",
    body: {},
  });
}

/** Owner dissolves org (fails if packages still bound). */
export async function dissolveOrg(
  orgId: string,
  token: string | null,
): Promise<{ ok: boolean; org_id: string }> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}`, {
    token,
    method: "DELETE",
  });
}

export async function listOrgSecrets(
  orgId: string,
  token: string | null,
): Promise<OrgSecret[]> {
  const data = await requestJson<{ items?: OrgSecret[] }>(
    `/v1/orgs/${encodeURIComponent(orgId)}/secrets`,
    { token },
  );
  return Array.isArray(data.items) ? data.items : [];
}

export function createOrgSecret(
  orgId: string,
  body: {
    name: string;
    kind: "model" | "provider";
    value: string;
    locator?: string;
    provider?: string;
  },
  token: string | null,
): Promise<OrgSecret> {
  return requestJson(`/v1/orgs/${encodeURIComponent(orgId)}/secrets`, {
    token,
    method: "POST",
    body,
  });
}

export function deleteOrgSecret(
  orgId: string,
  secretId: string,
  token: string | null,
): Promise<{ ok: boolean; secret_id: string }> {
  return requestJson(
    `/v1/orgs/${encodeURIComponent(orgId)}/secrets/${encodeURIComponent(secretId)}`,
    { token, method: "DELETE" },
  );
}
