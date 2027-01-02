"""Attempt and suite querying, file serving, visibility, deletion, and patching."""

from __future__ import annotations

import json
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.content.blob_io import BlobStoreProtocol, read_blob
from services.registry.content.files import (
    MAX_FILE_BYTES,
    FilePayload,
    PackageFileNotFound,
    PackageFileTooLarge,
    PackagePathError,
    file_payload,
    get_or_build_index,
    normalize_package_path,
    read_member,
)
from services.registry.dataset import RANKED_BOUND_KINDS, parse_task_refs
from services.registry.errors import RegistryAppError
from services.registry.inbox.protocol import InboxStoreProtocol
from services.registry.orgs.official import official_dataset_ids
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.paging import page_slice
from services.registry.results.dto import (
    AttemptFilesPayload,
    DeleteAttemptPayload,
    _run_ids_from_tasks_json,
    attempt_to_dict,
    suite_to_dict,
)
from services.registry.results.protocol import ResultStoreProtocol
from services.registry.results.rows import AttemptResultRow, SuiteResultRow
from services.registry.runtimes.service import attach_agent_refs


def visible_attempt(access: AccessPolicy, row: AttemptResultRow, auth: TokenInfo) -> bool:
    return access.visible_result(
        result_kind="attempt",
        result_id=row.run_id,
        visibility=row.visibility,
        uploaded_by=row.uploaded_by,
        auth=auth,
    )


def visible_suite(access: AccessPolicy, row: SuiteResultRow, auth: TokenInfo) -> bool:
    return access.visible_result(
        result_kind="suite",
        result_id=row.suite_run_id,
        visibility=row.visibility,
        uploaded_by=row.uploaded_by,
        auth=auth,
    )


def require_visible_attempt(
    results: ResultStoreProtocol, access: AccessPolicy, run_id: str, auth: TokenInfo
) -> AttemptResultRow:
    row = results.get_attempt(run_id)
    if row is None or not visible_attempt(access, row, auth):
        raise RegistryAppError("not_found", "attempt not found", http_status=404)
    return row


def require_visible_suite(
    results: ResultStoreProtocol, access: AccessPolicy, suite_run_id: str, auth: TokenInfo
) -> SuiteResultRow:
    row = results.get_suite(suite_run_id)
    if row is None or not visible_suite(access, row, auth):
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    return row


def suite_visible_attempt_ids(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    rows: list[SuiteResultRow],
    *,
    auth: TokenInfo,
) -> set[str]:
    run_ids: list[str] = []
    for row in rows:
        run_ids.extend(_run_ids_from_tasks_json(row.tasks_json))
    try:
        attempts = results.attempts_for_ids(run_ids)
    except Exception:  # noqa: BLE001
        return set()
    return {a.run_id for a in attempts if visible_attempt(access, a, auth)}


def gc_attempt_blob(
    results: ResultStoreProtocol, blobs: BlobStoreProtocol, blob_digest: str
) -> bool:
    if not blob_digest:
        return False
    if results.count_attempt_blob_refs(blob_digest) > 0:
        return False
    return bool(blobs.delete(blob_digest, prefix="results"))


def gc_suite_blob(results: ResultStoreProtocol, blobs: BlobStoreProtocol, blob_digest: str) -> bool:
    if not blob_digest:
        return False
    if results.count_suite_blob_refs(blob_digest) > 0:
        return False
    return bool(blobs.delete(blob_digest, prefix="suite-results"))


def delete_attempt_row(
    results: ResultStoreProtocol, blobs: BlobStoreProtocol, row: AttemptResultRow
) -> bool:
    results.delete_attempt(row.run_id)
    return gc_attempt_blob(results, blobs, row.blob_digest)


def collect_suite_linked_attempts(
    results: ResultStoreProtocol, suite_row: SuiteResultRow
) -> list[AttemptResultRow]:
    by_id: dict[str, AttemptResultRow] = {}
    for att in results.list_attempts_for_suite(suite_row.suite_run_id):
        by_id[att.run_id] = att
    run_ids = list(_run_ids_from_tasks_json(suite_row.tasks_json))
    try:
        refs = json.loads(suite_row.tasks_json)
    except (json.JSONDecodeError, TypeError):
        refs = []
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            extra = ref.get("attempt_run_ids")
            if isinstance(extra, list):
                for rid in extra:
                    text = str(rid or "").strip()
                    if text:
                        run_ids.append(text)
    for att in results.attempts_for_ids(run_ids):
        by_id[att.run_id] = att
    return list(by_id.values())


def list_attempts(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    *,
    auth: TokenInfo,
    dataset_id: str | None,
    task_id: str | None = None,
    standalone: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    rows = results.list_attempts(
        dataset_id=dataset_id or None,
        task_id=task_id or None,
        standalone=standalone,
        include_private=True,
    )
    items = [attempt_to_dict(r) for r in rows if visible_attempt(access, r, auth)]
    return {"items": items}


def serve_attempt_meta(
    results: ResultStoreProtocol, access: AccessPolicy, *, run_id: str, auth: TokenInfo
) -> dict[str, Any]:
    return attempt_to_dict(require_visible_attempt(results, access, run_id, auth))


def serve_attempt_content(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    run_id: str,
    auth: TokenInfo,
) -> tuple[Any, int, AttemptResultRow]:
    row = require_visible_attempt(results, access, run_id, auth)
    size = blobs.size(row.blob_digest, prefix="results")
    fh = blobs.open(row.blob_digest, prefix="results")
    if fh is None or size is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    return fh, int(size), row


def list_attempt_files(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    run_id: str,
    auth: TokenInfo,
) -> AttemptFilesPayload:
    row = require_visible_attempt(results, access, run_id, auth)
    archive = read_blob(blobs, row.blob_digest, prefix="results")
    if archive is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    try:
        index = get_or_build_index(archive, package_digest=row.blob_digest)
    except Exception as exc:  # noqa: BLE001
        raise RegistryAppError(
            "archive_error",
            f"cannot index attempt: {exc}",
            http_status=500,
        ) from exc
    return {
        "run_id": row.run_id,
        "dataset_id": row.dataset_id,
        "task_id": row.task_id,
        "digest": row.blob_digest,
        "items": index.list_items(),
    }


def read_attempt_file(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    run_id: str,
    file_path: str,
    auth: TokenInfo,
) -> FilePayload:
    row = require_visible_attempt(results, access, run_id, auth)
    try:
        safe_path = normalize_package_path(file_path)
    except PackagePathError as exc:
        raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc
    archive = read_blob(blobs, row.blob_digest, prefix="results")
    if archive is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    try:
        data, size, truncated = read_member(
            archive, safe_path, max_bytes=MAX_FILE_BYTES, allow_truncate=True
        )
    except PackagePathError as exc:
        raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc
    except PackageFileNotFound as exc:
        raise RegistryAppError(
            "not_found", f"file not found: {safe_path}", http_status=404
        ) from exc
    except PackageFileTooLarge as exc:
        raise RegistryAppError(
            "file_too_large",
            str(exc),
            http_status=413,
            extra={"max_bytes": MAX_FILE_BYTES, "path": exc.path, "size": exc.size},
        ) from exc
    return file_payload(safe_path, data, size=size, truncated=truncated)


def list_suites(
    results: ResultStoreProtocol,
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    inbox: InboxStoreProtocol,
    access: AccessPolicy,
    *,
    auth: TokenInfo,
    dataset_id: str | None,
    board: bool = False,
    uploaded_by: str | None = None,
    task_id: str | None = None,
    shared_org: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    want_shared_org = (shared_org or "").strip().casefold() or None
    if want_shared_org:
        if orgs.get_org(want_shared_org) is None:
            raise RegistryAppError("not_found", "org not found", http_status=404)
        if not AccessPolicy.is_admin(auth.scopes) and (
            not auth.user_id or orgs.membership(want_shared_org, auth.user_id) is None
        ):
            raise RegistryAppError("not_found", "org not found", http_status=404)
    rows = results.list_suites(
        dataset_id=dataset_id or None,
        include_private=True,
        shared_org=want_shared_org,
    )
    visible = [r for r in rows if visible_suite(access, r, auth)]
    if uploaded_by:
        want = (
            (auth.user_id or "") if uploaded_by.strip().casefold() == "me" else uploaded_by.strip()
        )
        visible = [] if not want else [r for r in visible if r.uploaded_by == want]
    if board:
        visible = [
            r
            for r in visible
            if r.complete and r.bound_kind in RANKED_BOUND_KINDS and r.board_listed
        ]
    want_task = (task_id or "").strip()
    if want_task:
        visible = [
            r
            for r in visible
            if any(
                str(ref.get("task_id") or "").strip() == want_task
                for ref in parse_task_refs(r.tasks_json)
            )
        ]
    page, total = page_slice(visible, limit=limit, offset=offset)
    attempt_ids = suite_visible_attempt_ids(results, access, page, auth=auth)
    official = official_dataset_ids(
        packages.list_releases(include_private=True),
        packages.list_sources(),
    )
    consents = inbox.list_agent_consents_for_suites([r.suite_run_id for r in page])
    payload: dict[str, Any] = {
        "items": [
            attach_agent_refs(
                suite_to_dict(r, attempt_content_ids=attempt_ids),
                official,
                consented=consents.get(r.suite_run_id) or set(),
            )
            for r in page
        ]
    }
    if limit is not None:
        payload["total"] = total
        payload["limit"] = limit
        payload["offset"] = offset
    return payload


def serve_suite_meta(
    results: ResultStoreProtocol,
    packages: PackageStoreProtocol,
    inbox: InboxStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    auth: TokenInfo,
) -> dict[str, Any]:
    row = require_visible_suite(results, access, suite_run_id, auth)
    attempt_ids = suite_visible_attempt_ids(results, access, [row], auth=auth)
    official = official_dataset_ids(
        packages.list_releases(include_private=True),
        packages.list_sources(),
    )
    consented = set(inbox.list_agent_consents(suite_run_id))
    return attach_agent_refs(
        suite_to_dict(row, attempt_content_ids=attempt_ids),
        official,
        consented=consented,
    )


def serve_suite_content(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    auth: TokenInfo,
) -> tuple[Any, int, SuiteResultRow]:
    row = require_visible_suite(results, access, suite_run_id, auth)
    size = blobs.size(row.blob_digest, prefix="suite-results")
    fh = blobs.open(row.blob_digest, prefix="suite-results")
    if fh is None or size is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    return fh, int(size), row


def delete_attempt(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    run_id: str,
    auth: TokenInfo,
) -> DeleteAttemptPayload:
    if not access.can_manage_result("attempt", run_id, auth, for_read=False):
        raise RegistryAppError("not_found", "attempt not found", http_status=404)
    row = results.get_attempt(run_id)
    if row is None:
        raise RegistryAppError("not_found", "attempt not found", http_status=404)
    blob_deleted = delete_attempt_row(results, blobs, row)
    return {
        "ok": True,
        "result_kind": "attempt",
        "result_id": run_id,
        "blob_deleted": blob_deleted,
    }


def delete_suite(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    with_attempts: bool,
    auth: TokenInfo,
) -> dict[str, Any]:
    if not access.can_manage_result("suite", suite_run_id, auth, for_read=False):
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    row = results.get_suite(suite_run_id)
    if row is None:
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    deleted_attempts: list[str] = []
    skipped_attempts: list[str] = []
    if with_attempts:
        for att in collect_suite_linked_attempts(results, row):
            if not (
                AccessPolicy.is_admin(auth.scopes)
                or (auth.user_id and att.uploaded_by == auth.user_id)
            ):
                skipped_attempts.append(att.run_id)
                continue
            delete_attempt_row(results, blobs, att)
            deleted_attempts.append(att.run_id)
    results.delete_suite(suite_run_id)
    blob_deleted = gc_suite_blob(results, blobs, row.blob_digest)
    payload: dict[str, Any] = {
        "ok": True,
        "result_kind": "suite",
        "result_id": suite_run_id,
        "blob_deleted": blob_deleted,
        "with_attempts": with_attempts,
        "deleted_attempts": deleted_attempts,
    }
    if skipped_attempts:
        payload["skipped_attempts"] = skipped_attempts
    return payload


def patch_attempt(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    *,
    run_id: str,
    visibility: str,
    auth: TokenInfo,
) -> dict[str, Any]:
    if not access.can_manage_result("attempt", run_id, auth, for_read=False):
        raise RegistryAppError("not_found", "attempt not found", http_status=404)
    if visibility not in {"public", "private"}:
        raise RegistryAppError(
            "invalid_request",
            "visibility must be public or private",
            http_status=400,
        )
    try:
        row = results.set_attempt_visibility(run_id, visibility)
    except LookupError as exc:
        raise RegistryAppError("not_found", "attempt not found", http_status=404) from exc
    return attempt_to_dict(row)


def patch_suite(
    results: ResultStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    visibility: str,
    auth: TokenInfo,
) -> dict[str, Any]:
    if not access.can_manage_result("suite", suite_run_id, auth, for_read=False):
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    if visibility not in {"public", "private"}:
        raise RegistryAppError(
            "invalid_request",
            "visibility must be public or private",
            http_status=400,
        )
    try:
        row = results.set_suite_visibility(suite_run_id, visibility)
    except LookupError as exc:
        raise RegistryAppError("not_found", "suite not found", http_status=404) from exc
    return suite_to_dict(row)


def mark_board_listed(results: ResultStoreProtocol, *, suite_run_id: str) -> dict[str, Any]:
    """Leaderboard approval flips ``board_listed`` (RequestService approve path)."""
    try:
        row = results.set_suite_board_listed(suite_run_id, True)
    except LookupError as exc:
        raise RegistryAppError("not_found", "suite not found", http_status=404) from exc
    return suite_to_dict(row)
