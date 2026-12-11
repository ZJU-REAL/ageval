"""Organization DTO serialization and text normalization helpers."""

from __future__ import annotations

from typing import Any, TypedDict

from services.registry.clock import now
from services.registry.errors import RegistryAppError
from services.registry.orgs.official import is_official_upload_org
from services.registry.orgs.rows import (
    MembershipRow,
    OrgInviteKeyRow,
    OrgRow,
    UserProfileRow,
)

DISPLAY_NAME_MAX = 80
DESCRIPTION_MAX = 500


class RemoveMemberPayload(TypedDict):
    ok: bool
    org_id: str
    user_id: str


class LeaveOrgPayload(TypedDict):
    ok: bool
    org_id: str
    left: bool


class DeleteOrgPayload(TypedDict):
    ok: bool
    org_id: str
    dissolved: bool


class OrgListPayload(TypedDict):
    items: list[dict[str, Any]]


class InviteListPayload(TypedDict):
    org_id: str
    items: list[dict[str, Any]]


class MemberListPayload(TypedDict):
    org_id: str
    items: list[dict[str, Any]]


def org_to_dict(row: OrgRow) -> dict[str, Any]:
    out: dict[str, Any] = {
        "org_id": row.org_id,
        "name": row.name,
        "display_name": row.display_name,
        "description": row.description,
        "is_claimable": row.is_claimable,
        "created_at": row.created_at,
        "official": is_official_upload_org(row.org_id),
    }
    if row.icon_key:
        out["icon_key"] = row.icon_key
    if row.icon_github:
        out["icon_github"] = row.icon_github
    return out


def membership_to_dict(
    row: MembershipRow,
    *,
    profile: UserProfileRow | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "org_id": row.org_id,
        "user_id": row.user_id,
        "role": row.role,
        "created_at": row.created_at,
    }
    if profile is not None:
        if profile.display_name:
            out["display_name"] = profile.display_name
        if profile.avatar_url:
            out["avatar_url"] = profile.avatar_url
        if profile.github_id:
            out["github_id"] = profile.github_id
    return out


def invite_key_to_dict(
    row: OrgInviteKeyRow,
    *,
    invite_key: str | None = None,
) -> dict[str, Any]:
    """Serialize invite key metadata for owner APIs.

    Pass ``invite_key`` only on create so the secret is returned once.
    List/revoke omit it; storage keeps hash + prefix only.
    """
    out: dict[str, Any] = {
        "key_id": row.key_id,
        "org_id": row.org_id,
        "token_prefix": row.token_prefix,
        "created_by": row.created_by,
        "max_uses": row.max_uses,
        "use_count": row.use_count,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "created_at": row.created_at,
        "active": row.revoked_at is None
        and (row.expires_at is None or row.expires_at > now())
        and (row.max_uses is None or row.use_count < row.max_uses),
    }
    if invite_key:
        out["invite_key"] = invite_key
    return out


def normalize_display_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise RegistryAppError("invalid_request", "display_name must be a string", http_status=400)
    name = " ".join(raw.split())
    if any(ord(ch) < 32 for ch in name):
        raise RegistryAppError(
            "invalid_request",
            "display_name cannot include control characters",
            http_status=400,
        )
    if len(name) > DISPLAY_NAME_MAX:
        raise RegistryAppError(
            "invalid_request",
            f"display_name must be at most {DISPLAY_NAME_MAX} characters",
            http_status=400,
        )
    return name


def normalize_description(raw: object, *, max_len: int) -> str:
    if not isinstance(raw, str):
        raise RegistryAppError(
            "invalid_request",
            "description must be a string",
            http_status=400,
        )
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if any(ord(ch) < 32 and ch != "\n" for ch in text):
        raise RegistryAppError(
            "invalid_request",
            "description cannot include control characters",
            http_status=400,
        )
    if len(text) > max_len:
        raise RegistryAppError(
            "invalid_request",
            f"description must be at most {max_len} characters",
            http_status=400,
        )
    return text
