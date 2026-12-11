"""Snapshot share metadata validation, summary parsing/merging, and public DTO."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypedDict

from services.registry.errors import RegistryAppError
from services.registry.shares.rows import SnapshotShareRow

from ageval.evidence.locators import run_locator, suite_run_locator
from ageval.registry.media_types import SHARE_SNAPSHOT_MEDIA_TYPE
from ageval.registry.share_snapshot import (
    SNAPSHOT_SHARE_KIND,
    archive_member_names,
    read_archive_member,
    scrub_structure,
    scrub_text,
)

SHARE_MODE_STATIC = "static"
SHARE_MODE_LIVE = "live"

_META_KEYS = frozenset(
    {
        "suite_run_id",
        "dataset_id",
        "dataset_version",
        "blob_digest",
        "size",
        "kind",
        "run_id",
        "mode",
    }
)
_PATCH_KEYS = frozenset({"summary", "heartbeat"})
_ACL_KEYS = frozenset({"visibility", "result_shares", "board_listed"})
_NOTE = "snapshot share; per-task evaluator verdicts only; no suite-level PASS"


class RevokeSharePayload(TypedDict):
    ok: bool
    token: str


class SnapshotAttemptPayload(TypedDict):
    run_id: str
    task_id: str
    dataset_id: str
    dataset_version: str
    suite_run_id: str
    status: object
    score: object
    error: object
    limit: object


class LiveFileItem(TypedDict):
    path: str
    type: str
    size: int


class SnapshotFilesPayload(TypedDict):
    run_id: str
    dataset_id: str
    digest: str
    items: list[LiveFileItem] | list[dict[str, Any]]


def require_str(meta: Mapping[str, object], key: str) -> str:
    value = meta.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RegistryAppError(
            "invalid_request",
            f"{key} is required",
            http_status=400,
        )
    return value.strip()


def share_mode(meta: Mapping[str, object]) -> str:
    raw = meta.get("mode", SHARE_MODE_STATIC)
    if raw in {None, ""}:
        return SHARE_MODE_STATIC
    if raw not in {SHARE_MODE_STATIC, SHARE_MODE_LIVE}:
        raise RegistryAppError(
            "invalid_request",
            "mode must be static or live",
            http_status=400,
        )
    return str(raw)


def reject_acl_and_unknown_keys(
    meta: Mapping[str, object], *, allowed_keys: frozenset[str]
) -> None:
    if _ACL_KEYS & set(meta):
        raise RegistryAppError(
            "invalid_request",
            "snapshot share does not accept catalog ACL fields",
            http_status=400,
        )
    unknown = set(meta) - allowed_keys
    if unknown:
        raise RegistryAppError(
            "invalid_request",
            "unknown keys: " + ", ".join(sorted(unknown)),
            http_status=400,
        )


def validate_create_meta(meta: Mapping[str, object]) -> str:
    reject_acl_and_unknown_keys(meta, allowed_keys=_META_KEYS)
    mode = share_mode(meta)
    kind = meta.get("kind")
    if kind is not None and kind != SNAPSHOT_SHARE_KIND:
        raise RegistryAppError(
            "invalid_request",
            "kind must be snapshot-share",
            http_status=400,
        )
    return mode


def validate_patch_meta(meta: Mapping[str, object]) -> Mapping[str, object]:
    reject_acl_and_unknown_keys(meta, allowed_keys=_PATCH_KEYS)
    incoming = meta.get("summary")
    if not isinstance(incoming, Mapping):
        raise RegistryAppError(
            "invalid_request",
            "summary is required",
            http_status=400,
        )
    return incoming


def summary_object(raw: bytes) -> dict[str, object]:
    try:
        summary = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryAppError(
            "invalid_request",
            "suite summary.json is not JSON",
            http_status=400,
        ) from exc
    if not isinstance(summary, dict):
        raise RegistryAppError(
            "invalid_request",
            "suite summary.json must be an object",
            http_status=400,
        )
    return summary


def summary_from_archive(
    archive: Path,
    *,
    suite_run_id: str,
    dataset_id: str,
    dataset_version: str,
) -> dict[str, object]:
    member = f"{suite_run_locator(suite_run_id)}/summary.json"
    raw = read_archive_member(archive, member)
    if raw is None:
        raise RegistryAppError(
            "invalid_request",
            "suite summary.json is missing from the snapshot",
            http_status=400,
        )
    summary = summary_object(raw)
    if str(summary.get("dataset_id") or "") != dataset_id:
        raise RegistryAppError(
            "invalid_request",
            "dataset_id does not match summary.json",
            http_status=400,
        )
    if str(summary.get("dataset_version") or "") != dataset_version:
        raise RegistryAppError(
            "invalid_request",
            "dataset_version does not match summary.json",
            http_status=400,
        )
    if summary.get("suite_run_id") and str(summary.get("suite_run_id")) != suite_run_id:
        raise RegistryAppError(
            "invalid_request",
            "suite_run_id does not match summary.json",
            http_status=400,
        )
    stamp_attempt_content(summary, set(archive_member_names(archive)))
    return summary


def merged_summary(row: SnapshotShareRow, incoming: Mapping[str, object]) -> dict[str, object]:
    if _ACL_KEYS & set(incoming):
        raise RegistryAppError(
            "invalid_request",
            "snapshot share does not accept catalog ACL fields",
            http_status=400,
        )
    try:
        current = json.loads(row.summary_json)
    except json.JSONDecodeError:
        current = {}
    if not isinstance(current, dict):
        current = {}
    merged: dict[str, object] = dict(current)
    merged.update(incoming)
    for field, expected in (
        ("suite_run_id", row.suite_run_id),
        ("dataset_id", row.dataset_id),
        ("dataset_version", row.dataset_version),
    ):
        value = incoming.get(field)
        if value not in {None, ""} and str(value) != expected:
            raise RegistryAppError(
                "invalid_request",
                f"{field} does not match the share",
                http_status=400,
            )
    merged["suite_run_id"] = row.suite_run_id
    merged["dataset_id"] = row.dataset_id
    merged["dataset_version"] = row.dataset_version
    cleaned = scrub_structure(merged)
    encoded = scrub_text(json.dumps(cleaned, sort_keys=True))
    try:
        parsed = json.loads(encoded)
    except json.JSONDecodeError as exc:
        raise RegistryAppError(
            "invalid_request",
            "summary is not JSON",
            http_status=400,
        ) from exc
    if not isinstance(parsed, dict):
        raise RegistryAppError(
            "invalid_request",
            "summary must be an object",
            http_status=400,
        )
    return parsed


def share_to_public_dict(row: SnapshotShareRow) -> dict[str, Any]:
    summary = json.loads(row.summary_json)
    if not isinstance(summary, dict):
        summary = {}
    raw_metrics = summary.get("metrics")
    metrics: dict[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}
    payload: dict[str, Any] = {
        "token": row.token,
        "path": f"/s/{row.token}",
        "kind": SNAPSHOT_SHARE_KIND,
        "media_type": SHARE_SNAPSHOT_MEDIA_TYPE,
        "suite_run_id": row.suite_run_id,
        "dataset_id": row.dataset_id,
        "dataset_version": row.dataset_version,
        "created_at": row.created_at,
        "blob_digest": row.blob_digest,
        "size": row.size,
        "pass_rate": summary.get("pass_rate", metrics.get("pass_rate")),
        "mean_score": summary.get("mean_score", metrics.get("mean_score")),
        "metrics": metrics,
        "task_refs": summary.get("task_refs") if isinstance(summary.get("task_refs"), list) else [],
        "agent_label": str(summary.get("agent_label") or ""),
        "model_label": str(summary.get("model_label") or ""),
        "exit_code": summary.get("exit_code", 0),
        "note": _NOTE,
        "run_id": row.run_id,
        "mode": row.mode or SHARE_MODE_STATIC,
        "updated_at": row.updated_at or row.created_at,
    }
    for key in (
        "status",
        "counts",
        "progress",
        "job_overlay",
        "actors_summary",
        "plugins",
        "config_fingerprint",
        "config_homogeneous",
    ):
        if key in summary:
            payload[key] = summary[key]
    return payload


def stamp_attempt_content(summary: dict[str, object], names: set[str]) -> None:
    refs = summary.get("task_refs")
    if not isinstance(refs, list):
        return
    stamped: list[object] = []
    for ref in refs:
        if not isinstance(ref, Mapping):
            stamped.append(ref)
            continue
        item = dict(ref)
        run_id = str(item.get("run_id") or "").strip()
        prefix = f"{run_locator(run_id)}/" if run_id else ""
        item["has_attempt_content"] = bool(prefix) and any(
            name.startswith(prefix) for name in names
        )
        stamped.append(item)
    summary["task_refs"] = stamped


def ref_for_run(summary: Mapping[str, object], run_id: str) -> Mapping[str, object] | None:
    refs = summary.get("task_refs")
    if not isinstance(refs, list):
        return None
    for ref in refs:
        if not isinstance(ref, Mapping):
            continue
        ids = [str(ref.get("run_id") or "").strip()]
        extra = ref.get("attempt_run_ids")
        if isinstance(extra, list):
            ids.extend(str(item).strip() for item in extra if item)
        previous = ref.get("previous")
        if isinstance(previous, list):
            for item in previous:
                if isinstance(item, Mapping) and item.get("run_id"):
                    ids.append(str(item["run_id"]).strip())
        if run_id in ids:
            return ref
    return None
