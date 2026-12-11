"""Result ACL sharing and read-only / live snapshot share operations."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ageval.application.registry_ops.live_share import (
    push_bound_live_share,
    read_live_share,
    source_hashes,
    write_live_share,
)
from ageval.application.registry_ops.results_inspect import (
    RevokeSnapshotResult,
    ShareResultPayload,
    SnapshotStatusResult,
    UnshareResultPayload,
    load_suite_summary,
    require_result_kind,
)
from ageval.application.registry_ops.snapshot_share import (
    _attempt_identity,
    build_single_attempt_snapshot,
    build_snapshot_share_archive,
    snapshot_share_scope,
)
from ageval.config.errors import ConfigError
from ageval.evidence.identity import dataset_identity
from ageval.evidence.locators import default_suite_runs_root, resolve_attempt_run_dir
from ageval.registry.client import RegistryError
from ageval.registry.resolve import resolve_dataset_root
from ageval.registry.share_snapshot import SNAPSHOT_SHARE_KIND

ClientFactory = Callable[..., Any]


def snapshot_token(token_or_url: str) -> str:
    text = token_or_url.strip()
    marker = "/s/"
    if marker in text:
        text = text.split(marker, 1)[1]
    text = text.split("?", 1)[0].split("#", 1)[0].strip().strip("/")
    if not text:
        raise ConfigError(
            "invalid_request",
            "snapshot token is required",
            location="token",
        )
    return text


def share_result(
    client_factory: ClientFactory,
    *,
    result_kind: str,
    result_id: str,
    share_orgs: list[str] | None = None,
    share_users: list[str] | None = None,
    registry_url: str | None = None,
) -> ShareResultPayload:
    """Share a private attempt/suite result with orgs and/or users (owner only)."""
    require_result_kind(result_kind)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    created: list[dict[str, object]] = []
    try:
        for org in share_orgs or []:
            created.append(
                client.share_result(
                    result_kind=result_kind,
                    result_id=result_id,
                    target_type="org",
                    target_id=org,
                )
            )
        for user in share_users or []:
            created.append(
                client.share_result(
                    result_kind=result_kind,
                    result_id=result_id,
                    target_type="user",
                    target_id=user,
                )
            )
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {
        "ok": True,
        "result_kind": result_kind,
        "result_id": result_id,
        "shares": created,
        "count": len(created),
    }


def unshare_result(
    client_factory: ClientFactory,
    *,
    result_kind: str,
    result_id: str,
    share_orgs: list[str] | None = None,
    share_users: list[str] | None = None,
    registry_url: str | None = None,
) -> UnshareResultPayload:
    """Revoke private result share grants (owner only)."""
    require_result_kind(result_kind)
    if not share_orgs and not share_users:
        raise ConfigError(
            "invalid_request",
            "provide at least one share_org or share_user to unshare",
            location="registry",
        )
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    removed: list[dict[str, object]] = []
    try:
        for org in share_orgs or []:
            removed.append(
                client.unshare_result(
                    result_kind=result_kind,
                    result_id=result_id,
                    target_type="org",
                    target_id=org,
                )
            )
        for user in share_users or []:
            removed.append(
                client.unshare_result(
                    result_kind=result_kind,
                    result_id=result_id,
                    target_type="user",
                    target_id=user,
                )
            )
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {
        "ok": True,
        "result_kind": result_kind,
        "result_id": result_id,
        "unshared": removed,
        "count": len(removed),
    }


def share_snapshot(
    client_factory: ClientFactory,
    dataset_root: Path | str,
    *,
    suite_run_id: str,
    run_id: str | None = None,
    hub_url: str | None = None,
    default_hub_url: str = "",
    registry_url: str | None = None,
    live: bool = False,
) -> dict[str, Any]:
    """Upload a read-only snapshot. Does not create or relabel a catalog suite."""
    root = resolve_dataset_root(dataset_root)
    stored_suite, stored_run = snapshot_share_scope(root, suite_run_id, run_id)
    suite_dir = default_suite_runs_root(root) / suite_run_id
    if live and stored_run:
        raise ConfigError(
            "invalid_request",
            "--live follows the whole suite; omit --run",
            location="--run",
        )
    if live and not suite_dir.is_dir():
        raise ConfigError(
            "invalid_request",
            "--live requires a local suite run",
            location="--suite-run",
        )
    if suite_dir.is_dir():
        summary = load_suite_summary(suite_dir)
        dataset_id, dataset_version = dataset_identity(
            summary, location=str(suite_dir / "summary.json")
        )
    else:
        dataset_id, dataset_version = _attempt_identity(resolve_attempt_run_dir(root, suite_run_id))
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    hub = (hub_url or default_hub_url or client.base_url or "").strip().rstrip("/")
    if not hub:
        raise ConfigError(
            "invalid_request",
            "set --hub-url or AGEVAL_HUB_URL",
            location="hub",
        )
    if live:
        bound = read_live_share(root, stored_suite)
        if bound and bound.get("token") and bound.get("last_error") != "not_found":
            bound["hub_url"] = hub
            bound["registry_url"] = client.base_url
            write_live_share(root, stored_suite, bound)
            synced = push_bound_live_share(root, stored_suite, include_files=True)
            if synced.get("ok") and not synced.get("skipped"):
                synced["dataset_id"] = dataset_id
                return synced
            if synced.get("error") != "not_found":
                raise ConfigError(
                    str(synced.get("error") or "sync_failed"),
                    "live share sync failed",
                    location="registry",
                )
    if suite_dir.is_dir():
        archive_bytes, blob_digest, size = build_snapshot_share_archive(
            root, suite_run_id, run_id=stored_run or None
        )
    else:
        archive_bytes, blob_digest, size = build_single_attempt_snapshot(root, suite_run_id)

    with tempfile.TemporaryDirectory(prefix="ageval-share-up-") as tmp_name:
        archive = Path(tmp_name) / "snapshot.tar.gz"
        archive.write_bytes(archive_bytes)
        try:
            info = client.create_snapshot_share(
                suite_run_id=stored_suite,
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                blob_digest=blob_digest,
                size=size,
                archive=archive,
                run_id=stored_run,
                mode="live" if live else "static",
            )
        except RegistryError as exc:
            raise ConfigError(exc.code, exc.message, location="registry") from exc
    token = str(info.get("token") or "")
    if live:
        write_live_share(
            root,
            stored_suite,
            {
                "mode": "live",
                "token": token,
                "registry_url": client.base_url,
                "hub_url": hub,
                "sources": source_hashes(root, stored_suite),
                "last_error": "",
            },
        )
    return {
        "ok": True,
        "shared": True,
        "kind": SNAPSHOT_SHARE_KIND,
        "mode": "live" if live else "static",
        "token": token,
        "path": info.get("path") or f"/s/{token}",
        "url": f"{hub}/s/{token}",
        "suite_run_id": stored_suite,
        "run_id": stored_run,
        "dataset_id": dataset_id,
    }


def sync_snapshot(
    client_factory: ClientFactory,
    dataset_root: Path | str,
    *,
    suite_run_id: str,
    include_files: bool = True,
    registry_url: str | None = None,
) -> dict[str, Any]:
    """Patch the live share bound to this local suite. Same token."""
    root = resolve_dataset_root(dataset_root)
    bound = read_live_share(root, suite_run_id)
    if not bound or not bound.get("token"):
        raise ConfigError(
            "invalid_request",
            "this suite has no live share; create one with share-snapshot --live",
            location=str(root / ".ageval" / "suite-runs" / suite_run_id),
        )
    if registry_url:
        client = client_factory(
            registry_url=registry_url, require_token=True, accept_results_url=True
        )
        bound["registry_url"] = client.base_url
        write_live_share(root, suite_run_id, bound)
    synced = push_bound_live_share(root, suite_run_id, include_files=include_files)
    if not synced.get("ok") or synced.get("skipped"):
        raise ConfigError(
            str(synced.get("error") or "sync_failed"),
            "live share sync failed",
            location="registry",
        )
    return synced


def snapshot_status(
    client_factory: ClientFactory,
    dataset_root: Path | str,
    *,
    suite_run_id: str,
    run_id: str | None = None,
    default_hub_url: str = "",
    registry_url: str | None = None,
) -> SnapshotStatusResult:
    """Whether this owner already has a snapshot link for the suite or job."""
    root = resolve_dataset_root(dataset_root)
    stored_suite, stored_run = snapshot_share_scope(root, suite_run_id, run_id)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        info = client.find_snapshot_share(suite_run_id=stored_suite, run_id=stored_run)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    if not info.get("shared"):
        return {
            "ok": True,
            "shared": False,
            "suite_run_id": stored_suite,
            "run_id": stored_run,
        }
    hub = (default_hub_url or client.base_url or "").strip().rstrip("/")
    token = str(info.get("token") or "")
    url = f"{hub}/s/{token}" if hub and token else str(info.get("path") or "")
    return {
        "ok": True,
        "shared": True,
        "token": token,
        "path": info.get("path") or f"/s/{token}",
        "url": url,
        "suite_run_id": stored_suite,
        "run_id": stored_run,
        "mode": str(info.get("mode") or "static"),
    }


def revoke_snapshot(
    client_factory: ClientFactory,
    token_or_url: str,
    *,
    registry_url: str | None = None,
) -> RevokeSnapshotResult:
    """Delete a snapshot share blob. Local suite files are not touched."""
    token = snapshot_token(token_or_url)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        info = client.delete_snapshot_share(token)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {
        "ok": True,
        "kind": "snapshot-share",
        "token": str(info.get("token") or token),
        "revoked": True,
    }
