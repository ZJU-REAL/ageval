"""Package release publishing, draft lifecycle, deletion, and visibility updates."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.clock import now
from services.registry.content.blob_io import BlobStoreProtocol, read_blob, sha256_file
from services.registry.dataset import DRAFT_SLOT, is_draft_version
from services.registry.errors import RegistryAppError
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages.artifacts import (
    gc_blob,
    gc_task_summary,
    store_task_summary,
    validate_archive,
    version_from_archive,
)
from services.registry.packages.builtin_agents import reserved_harness_leaf
from services.registry.packages.builtin_plugins import is_builtin_plugin_id
from services.registry.packages.catalog import with_download_count
from services.registry.packages.dto import DeleteReleaseResult, release_to_dict
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.packages.rows import DraftRow, ReleaseRow


@dataclass(frozen=True, slots=True)
class _ArchiveMeta:
    dataset_id: str
    version: str
    package_digest: str
    blob_digest: str
    media_type: str
    visibility: str
    slot: str
    org_id: str | None
    size: int
    size_on_disk: int
    package_kind: str


def _parse_archive_meta(
    meta: Mapping[str, object], archive: Path, *, max_upload: int
) -> _ArchiveMeta:
    size_on_disk = archive.stat().st_size
    if size_on_disk > max_upload:
        raise RegistryAppError(
            "payload_too_large",
            f"max {max_upload} bytes",
            http_status=413,
        )
    raw_org = str(meta.get("org_id") or meta.get("org") or "").strip()
    raw_size = meta.get("size")
    size = (
        int(raw_size)
        if isinstance(raw_size, int) and raw_size
        else (int(str(raw_size)) if raw_size else size_on_disk)
    )
    return _ArchiveMeta(
        dataset_id=str(meta.get("dataset_id") or ""),
        version=str(meta.get("version") or ""),
        package_digest=str(meta.get("package_digest") or ""),
        blob_digest=str(meta.get("blob_digest") or ""),
        media_type=str(meta.get("media_type") or ""),
        visibility=str(meta.get("visibility") or "private"),
        slot=str(meta.get("slot") or "").strip().casefold(),
        org_id=raw_org.casefold() if raw_org else None,
        size=size,
        size_on_disk=size_on_disk,
        package_kind=str(meta.get("package_kind") or "dataset").strip().casefold(),
    )


def _verify_blob_digest(archive: Path, parsed: _ArchiveMeta) -> None:
    actual_blob = sha256_file(archive)
    if actual_blob != parsed.blob_digest or parsed.size != parsed.size_on_disk:
        raise RegistryAppError(
            "digest_mismatch",
            "blob digest or size mismatch",
            http_status=400,
        )


def _may_replace(orgs: OrgStoreProtocol, existing: ReleaseRow, auth: TokenInfo) -> bool:
    if AccessPolicy.is_admin(auth.scopes):
        return True
    if not auth.user_id or not existing.org_id:
        return False
    mem = orgs.membership(existing.org_id, auth.user_id)
    return mem is not None and mem.role == "owner"


def _delete_existing_for_replace(
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    blobs: BlobStoreProtocol,
    *,
    dataset_id: str,
    version: str,
    replace: bool,
    auth: TokenInfo,
) -> ReleaseRow | None:
    existing = packages.get_by_version(dataset_id, version)
    if existing is None:
        return None
    if not replace:
        raise RegistryAppError("conflict", "release already exists", http_status=409)
    if not _may_replace(orgs, existing, auth):
        raise RegistryAppError("not_found", "release not found", http_status=404)
    packages.delete_release(dataset_id, version)
    gc_blob(packages, blobs, existing.blob_digest)
    return existing


def publish_release(
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    meta: Mapping[str, object],
    archive: Path,
    auth: TokenInfo,
    max_upload: int,
) -> dict[str, Any]:
    parsed = _parse_archive_meta(meta, archive, max_upload=max_upload)
    user_id = auth.user_id or ""
    if parsed.visibility not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    leaf = parsed.dataset_id.rsplit("/", 1)[-1]
    if is_builtin_plugin_id(parsed.dataset_id) or (
        parsed.package_kind == "plugin" and is_builtin_plugin_id(leaf)
    ):
        raise RegistryAppError(
            "plugin_id_reserved",
            f"{leaf} ships with ageval; it is not a Hub package",
            http_status=400,
        )
    if parsed.package_kind == "agent":
        hit = reserved_harness_leaf(parsed.dataset_id)
        if hit is not None:
            raise RegistryAppError(
                "agent_id_reserved",
                f"{hit} ships with ageval; it is not a Hub package",
                http_status=400,
            )
    if parsed.slot == DRAFT_SLOT or is_draft_version(parsed.version):
        return upsert_draft(
            packages,
            orgs,
            blobs,
            access,
            meta=meta,
            archive=archive,
            auth=auth,
            max_upload=max_upload,
        )
    if not parsed.org_id:
        raise RegistryAppError("org_required", "publish requires org_id", http_status=400)
    if orgs.get_org(parsed.org_id) is None:
        raise RegistryAppError("org_not_found", f"org {parsed.org_id!r} not found", http_status=400)
    if not AccessPolicy.is_admin(auth.scopes) and orgs.membership(parsed.org_id, user_id) is None:
        raise RegistryAppError(
            "forbidden",
            "must be org member to publish under this org",
            http_status=403,
        )
    _verify_blob_digest(archive, parsed)
    if parsed.package_kind not in {"dataset", "plugin", "agent"}:
        raise RegistryAppError(
            "invalid_request",
            "package_kind must be dataset, plugin or agent",
            http_status=400,
        )
    validate_archive(
        archive,
        package_kind=parsed.package_kind,
        media_type=parsed.media_type,
        package_digest=parsed.package_digest,
    )
    replace = bool(meta.get("replace")) or str(meta.get("replace") or "").lower() in {
        "1",
        "true",
        "yes",
    }
    existing_rel = _delete_existing_for_replace(
        packages,
        orgs,
        blobs,
        dataset_id=parsed.dataset_id,
        version=parsed.version,
        replace=replace,
        auth=auth,
    )
    row = ReleaseRow(
        dataset_id=parsed.dataset_id,
        version=parsed.version,
        visibility=parsed.visibility,
        package_digest=parsed.package_digest,
        blob_digest=parsed.blob_digest,
        size=parsed.size,
        media_type=parsed.media_type,
        created_at=now(),
        org_id=parsed.org_id,
        uploaded_by=user_id,
    )
    try:
        blobs.put_if_absent(parsed.blob_digest, archive, prefix="packages")
        packages.insert(row)
    except ValueError as exc:
        raise RegistryAppError("conflict", "release already exists", http_status=409) from exc
    store_task_summary(packages, archive, parsed.package_digest)
    if existing_rel is not None and existing_rel.package_digest != parsed.package_digest:
        gc_task_summary(packages, existing_rel.package_digest)
    payload = with_download_count(packages, release_to_dict(row), auth)
    if existing_rel is not None and replace:
        payload["replaced"] = True
    return payload


def upsert_draft(
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    meta: Mapping[str, object],
    archive: Path,
    auth: TokenInfo,
    max_upload: int,
) -> dict[str, Any]:
    parsed = _parse_archive_meta(meta, archive, max_upload=max_upload)
    user_id = auth.user_id or ""
    if not parsed.dataset_id:
        raise RegistryAppError("invalid_request", "dataset_id required", http_status=400)
    if parsed.visibility not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    if not parsed.org_id:
        raise RegistryAppError("org_required", "draft requires org_id", http_status=400)
    if orgs.get_org(parsed.org_id) is None:
        raise RegistryAppError("org_not_found", f"org {parsed.org_id!r} not found", http_status=400)
    if parsed.package_kind != "dataset":
        raise RegistryAppError(
            "invalid_request",
            "draft slot is only for dataset packages",
            http_status=400,
        )
    existing = packages.get_draft(parsed.dataset_id)
    if not access.can_write_draft(existing, org_id=parsed.org_id, auth=auth):
        raise RegistryAppError(
            "forbidden",
            "dataset collaborator or first-upload org member required",
            http_status=403,
        )
    _verify_blob_digest(archive, parsed)
    validate_archive(
        archive,
        package_kind="dataset",
        media_type=parsed.media_type,
        package_digest=parsed.package_digest,
    )
    old_blob = existing.blob_digest if existing else None
    row = DraftRow(
        dataset_id=parsed.dataset_id,
        org_id=parsed.org_id,
        visibility=parsed.visibility,
        package_digest=parsed.package_digest,
        blob_digest=parsed.blob_digest,
        size=parsed.size,
        media_type=parsed.media_type,
        package_kind="dataset",
        uploaded_by=user_id,
        updated_at=now(),
    )
    blobs.put_if_absent(parsed.blob_digest, archive, prefix="packages")
    stored = packages.upsert_draft(row)
    store_task_summary(packages, archive, parsed.package_digest)
    if existing is None and user_id:
        packages.upsert_dataset_acl(parsed.dataset_id, user_id, role="owner")
    if existing is not None and existing.package_digest != parsed.package_digest:
        gc_task_summary(packages, existing.package_digest)
    if old_blob and old_blob != parsed.blob_digest:
        gc_blob(packages, blobs, old_blob)
    payload = with_download_count(packages, release_to_dict(stored.as_release()), auth)
    payload["replaced"] = existing is not None
    return payload


def release_draft(
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    auth: TokenInfo,
    visibility: str | None = None,
    replace: bool = False,
    version: str | None = None,
) -> dict[str, Any]:
    draft = packages.get_draft(dataset_id)
    if draft is None or not access.can_release_draft(draft, auth):
        raise RegistryAppError("not_found", "draft not found", http_status=404)
    archive = read_blob(blobs, draft.blob_digest, prefix="packages")
    if archive is None:
        raise RegistryAppError("not_found", "draft blob missing", http_status=404)
    rel_version = (version or "").strip() or version_from_archive(archive)
    if not rel_version or is_draft_version(rel_version):
        raise RegistryAppError(
            "invalid_request",
            "release version is required and cannot be 'draft'",
            http_status=400,
        )
    vis = visibility or draft.visibility
    if vis not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    existing_rel = _delete_existing_for_replace(
        packages,
        orgs,
        blobs,
        dataset_id=dataset_id,
        version=rel_version,
        replace=replace,
        auth=auth,
    )
    row = ReleaseRow(
        dataset_id=dataset_id,
        version=rel_version,
        visibility=vis,
        package_digest=draft.package_digest,
        blob_digest=draft.blob_digest,
        size=draft.size,
        media_type=draft.media_type,
        created_at=now(),
        org_id=draft.org_id,
        uploaded_by=draft.uploaded_by or auth.user_id or "",
    )
    try:
        packages.insert(row)
    except ValueError as exc:
        raise RegistryAppError("conflict", "release already exists", http_status=409) from exc
    payload = with_download_count(packages, release_to_dict(row), auth)
    if existing_rel is not None and replace:
        payload["replaced"] = True
    payload["from_draft"] = True
    return payload


def delete_release(
    packages: PackageStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    version: str,
    auth: TokenInfo,
) -> DeleteReleaseResult:
    row = packages.get_by_version(dataset_id, version)
    if row is None or not access.can_manage_package(row, auth):
        raise RegistryAppError("not_found", "release not found", http_status=404)
    packages.delete_release(dataset_id, version)
    blob_deleted = gc_blob(packages, blobs, row.blob_digest)
    return {
        "ok": True,
        "dataset_id": dataset_id,
        "version": version,
        "blob_deleted": blob_deleted,
    }


def patch_visibility(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    version: str,
    visibility: str,
    auth: TokenInfo,
) -> dict[str, Any]:
    row = packages.get_by_version(dataset_id, version)
    if row is None or not access.can_manage_package(row, auth):
        raise RegistryAppError("not_found", "release not found", http_status=404)
    if visibility not in {"public", "private"}:
        raise RegistryAppError(
            "invalid_request",
            "visibility must be public or private",
            http_status=400,
        )
    try:
        updated = packages.set_release_visibility(dataset_id, version, visibility)
    except LookupError as exc:
        raise RegistryAppError("not_found", "release not found", http_status=404) from exc
    return with_download_count(packages, release_to_dict(updated), auth)
