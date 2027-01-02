"""Git-sourced dataset registration and commit health checks (#305)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.clock import now
from services.registry.content.blob_io import BlobStoreProtocol, read_blob
from services.registry.errors import RegistryAppError
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages.dto import AssetEntry, source_to_dict
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.packages.rows import ReleaseRow, SourceRow

from ageval.registry.ref import REGISTRY_GIT_URL_MESSAGE, validate_registry_git_url


@dataclass(frozen=True, slots=True)
class SourceRegistration:
    dataset_id: str
    version: str
    git_url: str
    commit: str
    eval_digest: str
    subdir: str
    visibility: str
    org_id: str
    task_ids: list[str]
    prepare: str
    assets: list[AssetEntry]


def _require_registry_git_url(git_url: str) -> str:
    try:
        return validate_registry_git_url(git_url)
    except ValueError as exc:
        raise RegistryAppError(
            "invalid_request", REGISTRY_GIT_URL_MESSAGE, http_status=400
        ) from exc


def parse_source_registration(body: Mapping[str, object]) -> SourceRegistration:
    dataset_id = str(body.get("dataset_id") or "").strip()
    version = str(body.get("version") or "").strip()
    git_url = str(body.get("git_url") or "").strip()
    commit = str(body.get("commit") or "").strip()
    eval_digest = str(body.get("eval_digest") or "").strip()
    subdir = str(body.get("subdir") or "").strip().strip("/")
    visibility = str(body.get("visibility") or "public")
    raw_org = str(body.get("org_id") or body.get("org") or "").strip()
    org_id = raw_org.casefold() if raw_org else ""
    task_ids_raw = body.get("task_ids")
    task_ids = (
        sorted({str(t).strip() for t in task_ids_raw if str(t).strip()})
        if isinstance(task_ids_raw, list)
        else []
    )
    prepare = str(body.get("prepare") or "").strip().removeprefix("./")
    if prepare and ".." in Path(prepare).parts:
        raise RegistryAppError("invalid_request", "bad prepare path", http_status=400)
    assets: list[AssetEntry] = []
    assets_raw = body.get("assets")
    if isinstance(assets_raw, list):
        for item in assets_raw:
            if not isinstance(item, Mapping):
                continue
            path = str(item.get("path") or "").strip()
            sha = str(item.get("sha256") or "").strip()
            if path and sha:
                assets.append({"path": path, "sha256": sha})
    if not dataset_id or not version or not git_url or not commit or not eval_digest:
        raise RegistryAppError(
            "invalid_request",
            "dataset_id, version, git_url, commit and eval_digest are required",
            http_status=400,
        )
    git_url = _require_registry_git_url(git_url)
    if visibility not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    if subdir and ".." in Path(subdir).parts:
        raise RegistryAppError("invalid_request", "bad subdir", http_status=400)
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise RegistryAppError(
            "invalid_request", "commit must be a full 40-char sha", http_status=400
        )
    digest_hex = eval_digest.removeprefix("sha256:")
    if len(digest_hex) != 64 or any(c not in "0123456789abcdef" for c in digest_hex):
        raise RegistryAppError(
            "invalid_request", "eval_digest must be sha256:<64 hex>", http_status=400
        )
    # Ownership follows the publish model: the dataset belongs to an
    # org (explicit, or the dataset_id prefix) and the caller must be
    # a member of it.
    if not org_id and "/" in dataset_id:
        org_id = dataset_id.split("/", 1)[0].casefold()
    if not org_id:
        raise RegistryAppError(
            "org_required",
            "register requires org_id or an org/name dataset_id",
            http_status=400,
        )
    return SourceRegistration(
        dataset_id=dataset_id,
        version=version,
        git_url=git_url,
        commit=commit,
        eval_digest=eval_digest,
        subdir=subdir,
        visibility=visibility,
        org_id=org_id,
        task_ids=task_ids,
        prepare=prepare,
        assets=assets,
    )


def eval_digest_of_release(blobs: BlobStoreProtocol, release: ReleaseRow) -> str | None:
    """Recompute eval_digest from an uploaded blob, when it is present."""
    from ageval.registry.archive import extract_archive
    from ageval.registry.digest import compute_eval_digest

    archive = read_blob(blobs, release.blob_digest, prefix="packages")
    if archive is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="ageval-src-") as tmp:
            root = Path(tmp)
            (root / "package.tar.gz").write_bytes(archive)
            extract_archive(root / "package.tar.gz", root / "pkg")
            return compute_eval_digest(root / "pkg")
    except Exception:  # noqa: BLE001 - unverifiable blob: do not block registration
        return None


def register_source(
    packages: PackageStoreProtocol,
    orgs: OrgStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    body: Mapping[str, object],
    auth: TokenInfo,
) -> dict[str, Any]:
    """Register a git-sourced version without uploading files (#305).

    Same ``dataset_id@version`` with a different ``eval_digest`` is a
    conflict; a matching digest is idempotent (README-only changes keep
    the digest and are accepted).
    """
    req = parse_source_registration(body)
    if orgs.get_org(req.org_id) is None:
        raise RegistryAppError("org_not_found", f"org {req.org_id!r} not found", http_status=400)
    user_id = auth.user_id or ""
    if not AccessPolicy.is_admin(auth.scopes) and orgs.membership(req.org_id, user_id) is None:
        raise RegistryAppError(
            "forbidden", "must be org member to register under this org", http_status=403
        )
    existing = packages.get_source(req.dataset_id, req.version)
    if existing is not None:
        if not access.can_manage_source(existing, auth):
            raise RegistryAppError(
                "forbidden",
                "must be org member to update this source",
                http_status=403,
            )
        if existing.org_id and req.org_id != existing.org_id:
            raise RegistryAppError(
                "forbidden",
                "org_id does not match existing source org",
                http_status=403,
            )
        if existing.eval_digest != req.eval_digest:
            raise RegistryAppError(
                "eval_digest_mismatch",
                "tasks changed, bump version",
                http_status=409,
            )
        # Same scoring files at a newer commit (e.g. README-only):
        # refresh the pinned source fields in place.
        refreshed = SourceRow(
            dataset_id=req.dataset_id,
            version=req.version,
            git_url=req.git_url,
            commit=req.commit,
            eval_digest=req.eval_digest,
            subdir=req.subdir,
            org_id=existing.org_id or req.org_id,
            visibility=req.visibility,
            uploaded_by=existing.uploaded_by or user_id,
            tasks_json=json.dumps(req.task_ids),
            source_available=True,
            created_at=existing.created_at,
            prepare=req.prepare,
            assets_json=json.dumps(req.assets),
        )
        packages.update_source(refreshed)
        return source_to_dict(refreshed)
    release = packages.get_by_version(req.dataset_id, req.version)
    if release is not None:
        if not AccessPolicy.is_admin(auth.scopes) and (
            not release.org_id or not user_id or orgs.membership(release.org_id, user_id) is None
        ):
            raise RegistryAppError(
                "forbidden",
                "must be org member to register a source for this release",
                http_status=403,
            )
        if release.org_id and req.org_id != release.org_id:
            raise RegistryAppError(
                "forbidden",
                "org_id does not match existing release org",
                http_status=403,
            )
        uploaded = eval_digest_of_release(blobs, release)
        if uploaded is None:
            raise RegistryAppError(
                "eval_digest_mismatch",
                "cannot verify eval_digest against the uploaded release",
                http_status=409,
            )
        if uploaded != req.eval_digest:
            raise RegistryAppError(
                "eval_digest_mismatch",
                "tasks changed, bump version",
                http_status=409,
            )
    row = SourceRow(
        dataset_id=req.dataset_id,
        version=req.version,
        git_url=req.git_url,
        commit=req.commit,
        eval_digest=req.eval_digest,
        subdir=req.subdir,
        org_id=(release.org_id if release is not None and release.org_id else req.org_id),
        visibility=req.visibility,
        uploaded_by=user_id,
        tasks_json=json.dumps(req.task_ids),
        source_available=True,
        created_at=now(),
        prepare=req.prepare,
        assets_json=json.dumps(req.assets),
    )
    try:
        packages.insert_source(row)
    except ValueError as exc:
        raise RegistryAppError("conflict", "source already exists", http_status=409) from exc
    return source_to_dict(row)


def check_source_health(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    version: str,
    auth: TokenInfo,
) -> dict[str, Any]:
    """Mark a source version unavailable when its commit is unreachable."""
    row = packages.get_source(dataset_id, version)
    if row is None or not access.visible_source(row, auth):
        raise RegistryAppError("not_found", "source not found", http_status=404)
    if not access.can_manage_source(row, auth):
        raise RegistryAppError(
            "forbidden", "must be org member to check source health", http_status=403
        )
    _require_registry_git_url(row.git_url)
    proc = subprocess.run(
        ["git", "ls-remote", "--", row.git_url, row.commit],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    # ls-remote with a raw sha pattern lists nothing even when reachable;
    # reachability is proven by a successful listing of HEAD.
    if proc.returncode != 0:
        proc = subprocess.run(
            ["git", "ls-remote", "--", row.git_url, "HEAD"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    available = proc.returncode == 0
    packages.set_source_available(dataset_id, version, available)
    updated = packages.get_source(dataset_id, version)
    if updated is None:
        raise RegistryAppError("not_found", "source not found", http_status=404)
    return source_to_dict(updated)
