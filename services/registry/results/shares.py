"""Result ACL share management (org and user shares)."""

from __future__ import annotations

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.errors import RegistryAppError
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.orgs.rows import normalize_user_id
from services.registry.results.dto import (
    OkPayload,
    ShareListPayload,
    SharePayload,
    share_to_dict,
)
from services.registry.results.protocol import ResultStoreProtocol


def list_shares(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    *,
    result_kind: str,
    result_id: str,
    auth: TokenInfo,
) -> ShareListPayload:
    if not access.can_manage_result(result_kind, result_id, auth, for_read=False):
        raise RegistryAppError("not_found", "result not found", http_status=404)
    shares = results.list_result_shares(result_kind=result_kind, result_id=result_id)
    return {
        "result_kind": result_kind,
        "result_id": result_id,
        "items": [share_to_dict(s) for s in shares],
    }


def add_share(
    results: ResultStoreProtocol,
    orgs: OrgStoreProtocol,
    access: AccessPolicy,
    *,
    result_kind: str,
    result_id: str,
    target_type: str,
    target_id: str,
    auth: TokenInfo,
) -> SharePayload:
    if not access.can_manage_result(result_kind, result_id, auth, for_read=False):
        raise RegistryAppError("not_found", "result not found", http_status=404)
    target_type = target_type.strip()
    target_id = target_id.strip()
    if target_type not in {"org", "user"} or not target_id:
        raise RegistryAppError(
            "invalid_request",
            "target_type (org|user) and target_id required",
            http_status=400,
        )
    if target_type == "user":
        target_id = normalize_user_id(target_id) or target_id.casefold()
    else:
        target_id = target_id.casefold()
        if orgs.get_org(target_id) is None:
            raise RegistryAppError(
                "org_not_found",
                f"org {target_id!r} not found",
                http_status=400,
            )
    try:
        share = results.add_result_share(
            result_kind=result_kind,
            result_id=result_id,
            target_type=target_type,
            target_id=target_id,
        )
    except ValueError as exc:
        raise RegistryAppError("conflict", "share already exists", http_status=409) from exc
    return share_to_dict(share)


def remove_share(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    *,
    result_kind: str,
    result_id: str,
    target_type: str,
    target_id: str,
    auth: TokenInfo,
) -> OkPayload:
    if not access.can_manage_result(result_kind, result_id, auth, for_read=False):
        raise RegistryAppError("not_found", "result not found", http_status=404)
    target_type = target_type.strip()
    target_id = target_id.strip()
    if target_type == "user":
        target_id = normalize_user_id(target_id) or target_id.casefold()
    else:
        target_id = target_id.casefold()
    try:
        results.remove_result_share(
            result_kind=result_kind,
            result_id=result_id,
            target_type=target_type,
            target_id=target_id,
        )
    except LookupError as exc:
        raise RegistryAppError("not_found", "share not found", http_status=404) from exc
    return {"ok": True}
