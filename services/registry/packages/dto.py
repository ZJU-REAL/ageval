"""Package release DTO helpers."""

from __future__ import annotations

import contextlib
import json
from typing import Any, TypedDict

from services.registry.packages.rows import ReleaseRow, SourceRow


class AssetEntry(TypedDict):
    path: str
    sha256: str


class PluginSlotEntry(TypedDict):
    id: str
    kind: str
    entry: str
    priority: int


class DeleteReleaseResult(TypedDict):
    ok: bool
    dataset_id: str
    version: str
    blob_deleted: bool


class FavoriteResult(TypedDict):
    dataset_id: str
    package_kind: str
    favorite_count: int
    favorited: bool


class PackageFilesResult(TypedDict):
    dataset_id: str
    digest: str
    version: str
    items: list[dict[str, Any]]


class PackageTasksResult(TypedDict):
    dataset_id: str
    digest: str
    version: str
    items: list[dict[str, Any]]
    total: int
    limit: int | None
    offset: int
    has_shared: bool
    overlay_prefixes: list[str]


class AgentPreview(TypedDict):
    agent_id: str
    version: str
    format: str
    label: str | None
    description: str | None
    tags: list[str]
    binding: dict[str, Any]
    files: list[str]


def package_kind_for_media_type(media_type: str) -> str:
    """Derive list/meta ``package_kind`` from the current vnd.ageval types only."""
    from ageval.registry.media_types import (
        AGENT_MEDIA_TYPE,
        DATASET_MEDIA_TYPE,
        PLUGIN_MEDIA_TYPE,
    )

    if media_type == PLUGIN_MEDIA_TYPE:
        return "plugin"
    if media_type == AGENT_MEDIA_TYPE:
        return "agent"
    if media_type == DATASET_MEDIA_TYPE:
        return "dataset"
    raise ValueError(f"unknown package media_type: {media_type!r}")


def release_to_dict(row: ReleaseRow) -> dict[str, Any]:
    out: dict[str, Any] = {
        "dataset_id": row.dataset_id,
        "version": row.version,
        "visibility": row.visibility,
        "package_digest": row.package_digest,
        "blob_digest": row.blob_digest,
        "size": row.size,
        "media_type": row.media_type,
        "created_at": row.created_at,
    }
    with contextlib.suppress(ValueError):
        out["package_kind"] = package_kind_for_media_type(row.media_type)
    if row.org_id:
        out["org_id"] = row.org_id
    from services.registry.orgs.official import is_official_upload_org

    out["official"] = is_official_upload_org(row.org_id)
    if row.uploaded_by:
        out["uploaded_by"] = row.uploaded_by
    if row.version == "draft":
        out["slot"] = "draft"
        out["is_draft"] = True
    return out


def source_to_dict(row: SourceRow) -> dict[str, Any]:
    """Source-only registration payload (no blob was uploaded)."""
    from services.registry.orgs.official import is_official_upload_org

    try:
        task_ids = json.loads(row.tasks_json)
    except (TypeError, json.JSONDecodeError):
        task_ids = []
    try:
        assets = json.loads(row.assets_json)
    except (TypeError, json.JSONDecodeError):
        assets = []
    return {
        "dataset_id": row.dataset_id,
        "version": row.version,
        "visibility": row.visibility,
        "package_digest": "",
        "blob_digest": "",
        "size": 0,
        "media_type": "",
        "package_kind": "dataset",
        "created_at": row.created_at,
        "official": is_official_upload_org(row.org_id),
        "source_only": True,
        "git_url": row.git_url,
        "commit": row.commit,
        "eval_digest": row.eval_digest,
        "subdir": row.subdir,
        "source_available": row.source_available,
        "task_ids": task_ids if isinstance(task_ids, list) else [],
        "prepare": row.prepare,
        "has_prepare": bool(row.prepare),
        "assets": assets if isinstance(assets, list) else [],
        **({"org_id": row.org_id} if row.org_id else {}),
        **({"uploaded_by": row.uploaded_by} if row.uploaded_by else {}),
    }
