"""Attempt and suite result uploads, slot amendments, and dataset task-set binding."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.clock import now
from services.registry.content.blob_io import BlobStoreProtocol, read_blob, sha256_file
from services.registry.content.files import get_or_build_index
from services.registry.dataset import (
    BOUND_DRAFT,
    BOUND_RELEASE,
    BOUND_SOURCE,
    BOUND_UNKNOWN,
    is_draft_version,
    suite_is_complete,
    task_ids_from_file_paths,
    task_set_digest,
)
from services.registry.errors import RegistryAppError
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.results.dto import attempt_to_dict, suite_to_dict
from services.registry.results.protocol import ResultStoreProtocol
from services.registry.results.query import gc_attempt_blob, gc_suite_blob
from services.registry.results.rows import AttemptResultRow, SuiteResultRow

_BUILTIN_PLUGIN_IDS = frozenset({"default", "acp", "openai-http", "anthropic-http"})


def _previous_run_ids(ref: Mapping[str, object]) -> set[str]:
    raw = ref.get("previous")
    if not isinstance(raw, list):
        return set()
    out: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        rid = item.get("run_id")
        if rid is None:
            continue
        text = str(rid).strip()
        if text:
            out.add(text)
    return out


def _current_run_ids(ref: Mapping[str, object]) -> set[str]:
    out: set[str] = set()
    rid = ref.get("run_id")
    if rid is not None and str(rid).strip():
        out.add(str(rid).strip())
    extra = ref.get("attempt_run_ids")
    if isinstance(extra, list):
        for item in extra:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                out.add(text)
    return out


def _dump_error(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _dump_parent_doc(value: object) -> str:
    if not isinstance(value, Mapping) or not value.get("parent_attempt_id"):
        return ""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _refuse_snapshot_share_import(meta: Mapping[str, object], archive: Path) -> None:
    from ageval.registry.share_snapshot import (
        SNAPSHOT_SHARE_KIND,
        archive_contains_snapshot_marker,
    )

    if str(meta.get("kind") or "") == SNAPSHOT_SHARE_KIND or archive_contains_snapshot_marker(
        archive
    ):
        raise RegistryAppError(
            "share_not_importable",
            "snapshot share cannot be imported as a catalog result",
            http_status=400,
        )


def _is_replace_flag(meta: Mapping[str, object]) -> bool:
    raw = meta.get("replace")
    return bool(raw) or str(raw or "").lower() in {"1", "true", "yes"}


def _can_overwrite(uploaded_by: str, auth: TokenInfo) -> bool:
    return AccessPolicy.is_admin(auth.scopes) or bool(auth.user_id and uploaded_by == auth.user_id)


def _check_upload_size(archive: Path, *, max_upload: int) -> int:
    size_on_disk = archive.stat().st_size
    if size_on_disk > max_upload:
        raise RegistryAppError(
            "payload_too_large",
            f"max {max_upload} bytes",
            http_status=413,
        )
    return size_on_disk


def _verify_upload_digest(archive: Path, *, blob_digest: str, size: int, size_on_disk: int) -> None:
    actual_blob = sha256_file(archive)
    if actual_blob != blob_digest or size != size_on_disk:
        raise RegistryAppError(
            "digest_mismatch",
            "blob digest or size mismatch",
            http_status=400,
        )


def _parse_int_size(meta: Mapping[str, object], fallback: int) -> int:
    raw = meta.get("size")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw:
        return raw
    return int(str(raw)) if raw else fallback


def _parse_float(value: object) -> float:
    if isinstance(value, int | float | str | bytes | bytearray):
        return float(value)
    raise TypeError


def _parse_int(value: object) -> int:
    if isinstance(value, int | float | str | bytes | bytearray):
        return int(value)
    raise TypeError


def _parse_suite_metrics(
    body: Mapping[str, object],
) -> tuple[dict[str, object], float, float]:
    raw_metrics = body.get("metrics")
    metrics: dict[str, object] = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
    raw_pass = body.get("pass_rate", metrics.get("pass_rate", 0.0))
    raw_mean = body.get("mean_score", metrics.get("mean_score", 0.0))
    try:
        pass_rate = _parse_float(raw_pass)
        mean_score = _parse_float(raw_mean)
    except (TypeError, ValueError) as exc:
        raise RegistryAppError(
            "invalid_request",
            "pass_rate/mean_score must be numeric",
            http_status=400,
        ) from exc
    return metrics, pass_rate, mean_score


def _build_suite_config_payload(meta: Mapping[str, object]) -> dict[str, object]:
    config_payload: dict[str, object] = {}
    if meta.get("config_fingerprint"):
        config_payload["config_fingerprint"] = str(meta["config_fingerprint"])
    if "config_homogeneous" in meta:
        config_payload["config_homogeneous"] = bool(meta.get("config_homogeneous"))
    actors_raw = meta.get("actors_summary")
    if isinstance(actors_raw, list):
        config_payload["actors_summary"] = [a for a in actors_raw if isinstance(a, dict)]
    overlay_raw = meta.get("job_overlay")
    if isinstance(overlay_raw, dict) and overlay_raw:
        config_payload["job_overlay"] = overlay_raw
    plugins_raw = meta.get("plugins")
    if isinstance(plugins_raw, list):
        plugins: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in plugins_raw:
            if not isinstance(item, Mapping):
                continue
            pid = str(item.get("plugin_id") or "").strip()
            key = pid.casefold()
            if not pid or key in seen or key in _BUILTIN_PLUGIN_IDS:
                continue
            seen.add(key)
            entry = {"plugin_id": pid}
            ver = str(item.get("version") or "").strip()
            if ver:
                entry["version"] = ver
            plugins.append(entry)
        if plugins:
            config_payload["plugins"] = plugins
    eval_digest = str(meta.get("eval_digest") or "")
    if eval_digest:
        config_payload["eval_digest"] = eval_digest
    return config_payload


def bound_task_ids(
    packages: PackageStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    dataset_id: str,
    dataset_version: str,
    *,
    auth: TokenInfo,
    eval_digest: str | None = None,
) -> tuple[str, frozenset[str]]:
    """Resolve bound package + task set at upload time.

    Release match wins. Otherwise a live draft the caller may see is
    draft-bound. A registered git source whose ``eval_digest`` matches
    the upload is source-bound (ranked once approved); a mismatch or an
    unregistered source stays unknown (stored, not ranked).
    Unauthorized draft reads and missing packages -> unknown / empty set
    (incomplete, not on the public board; no existence leak).
    """
    release = None
    draft = None
    if is_draft_version(dataset_version):
        draft = packages.get_draft(dataset_id)
        if draft is not None and not access.entitled_to_draft(draft, auth):
            return BOUND_UNKNOWN, frozenset()
        kind = BOUND_DRAFT if draft is not None else BOUND_UNKNOWN
    else:
        release = packages.get_by_version(dataset_id, dataset_version)
        if release is not None:
            kind = BOUND_RELEASE
        else:
            draft = packages.get_draft(dataset_id)
            if draft is not None and not access.entitled_to_draft(draft, auth):
                return BOUND_UNKNOWN, frozenset()
            kind = BOUND_DRAFT if draft is not None else BOUND_UNKNOWN
    blob = None
    digest = ""
    if release is not None:
        blob = read_blob(blobs, release.blob_digest, prefix="packages")
        digest = release.package_digest
    elif draft is not None:
        blob = read_blob(blobs, draft.blob_digest, prefix="packages")
        digest = draft.package_digest
    if blob is None:
        if kind == BOUND_UNKNOWN:
            source = packages.get_source(dataset_id, dataset_version)
            visible_source = source is not None and (
                source.visibility == "public"
                or AccessPolicy.is_admin(auth.scopes)
                or bool(auth.user_id and source.uploaded_by == auth.user_id)
            )
            if visible_source and source is not None and eval_digest == source.eval_digest:
                try:
                    ids = json.loads(source.tasks_json)
                except (TypeError, json.JSONDecodeError):
                    ids = []
                if isinstance(ids, list):
                    return BOUND_SOURCE, frozenset(str(t).strip() for t in ids if str(t).strip())
        return kind, frozenset()
    try:
        index = get_or_build_index(blob, package_digest=digest or "bound")
        paths = [str(item.get("path") or "") for item in index.list_items()]
    except Exception:  # noqa: BLE001 - fail closed to incomplete
        return kind, frozenset()
    return kind, task_ids_from_file_paths(paths)


def upload_attempt(
    results: ResultStoreProtocol,
    blobs: BlobStoreProtocol,
    *,
    meta: Mapping[str, object],
    archive: Path,
    auth: TokenInfo,
    max_upload: int,
) -> dict[str, Any]:
    size_on_disk = _check_upload_size(archive, max_upload=max_upload)
    _refuse_snapshot_share_import(meta, archive)
    run_id = str(meta.get("run_id") or "")
    dataset_id = str(meta.get("dataset_id") or "")
    dataset_version = str(meta.get("dataset_version") or "").strip()
    task_id = str(meta.get("task_id") or "")
    lock_digest = str(meta.get("lock_digest") or "")
    status = str(meta.get("status") or "")
    visibility = str(meta.get("visibility") or "private")
    blob_digest = str(meta.get("blob_digest") or "")
    size = _parse_int_size(meta, size_on_disk)
    suite_run_id = str(meta.get("suite_run_id") or "").strip()
    environment = str(meta.get("environment") or "").strip()
    agent_label = str(meta.get("agent_label") or "").strip()
    model_label = str(meta.get("model_label") or "").strip()
    score: float | None = None
    raw_score = meta.get("score")
    if isinstance(raw_score, bool):
        raw_score = None
    if isinstance(raw_score, int | float):
        score = float(raw_score)
    error_json = _dump_error(meta.get("error"))
    raw_limit = meta.get("limit")
    limit_name = raw_limit.strip() if isinstance(raw_limit, str) and raw_limit.strip() else None
    if not run_id or not dataset_id or not dataset_version:
        raise RegistryAppError(
            "invalid_request",
            "run_id, dataset_id, and dataset_version required",
            http_status=400,
        )
    if visibility not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    _verify_upload_digest(archive, blob_digest=blob_digest, size=size, size_on_disk=size_on_disk)
    replace = _is_replace_flag(meta)
    existing = results.get_attempt(run_id)
    if existing is not None:
        if not replace:
            raise RegistryAppError(
                "conflict",
                "attempt result already exists",
                http_status=409,
            )
        if not _can_overwrite(existing.uploaded_by, auth):
            raise RegistryAppError("not_found", "attempt not found", http_status=404)
        results.delete_attempt(run_id)
        gc_attempt_blob(results, blobs, existing.blob_digest)
    row = AttemptResultRow(
        run_id=run_id,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        task_id=task_id,
        lock_digest=lock_digest,
        status=status,
        visibility=visibility,
        blob_digest=blob_digest,
        size=size,
        created_at=now(),
        uploaded_by=auth.user_id or "",
        suite_run_id=suite_run_id,
        environment=environment,
        agent_label=agent_label,
        model_label=model_label,
        score=score,
        error_json=error_json,
        limit_name=limit_name,
        fork_json=_dump_parent_doc(meta.get("fork")),
        replay_json=_dump_parent_doc(meta.get("replay")),
    )
    try:
        blobs.put_if_absent(blob_digest, archive, prefix="results")
        results.insert_attempt(row)
    except ValueError as exc:
        raise RegistryAppError(
            "conflict",
            "attempt result already exists",
            http_status=409,
        ) from exc
    payload = attempt_to_dict(row)
    if existing is not None and replace:
        payload["replaced"] = True
    return payload


def upload_suite(
    results: ResultStoreProtocol,
    packages: PackageStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    meta: Mapping[str, object],
    archive: Path,
    auth: TokenInfo,
    max_upload: int,
) -> dict[str, Any]:
    size_on_disk = _check_upload_size(archive, max_upload=max_upload)
    _refuse_snapshot_share_import(meta, archive)
    suite_run_id = str(meta.get("suite_run_id") or "")
    dataset_id = str(meta.get("dataset_id") or "")
    dataset_version = str(meta.get("dataset_version") or "")
    visibility = str(meta.get("visibility") or "private")
    blob_digest = str(meta.get("blob_digest") or "")
    size = _parse_int_size(meta, size_on_disk)
    if not suite_run_id or not dataset_id or not dataset_version.strip():
        raise RegistryAppError(
            "invalid_request",
            "suite_run_id, dataset_id, and dataset_version required",
            http_status=400,
        )
    if visibility not in {"private", "public"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    if "pass" in meta or "verdict" in meta or meta.get("suite_pass") is not None:
        raise RegistryAppError(
            "invalid_request",
            "suite-level PASS/verdict fields are not accepted",
            http_status=400,
        )
    _verify_upload_digest(archive, blob_digest=blob_digest, size=size, size_on_disk=size_on_disk)
    raw_refs = meta.get("task_refs")
    task_refs: list[object] = list(raw_refs) if isinstance(raw_refs, list) else []
    metrics, pass_rate, mean_score = _parse_suite_metrics(meta)
    try:
        exit_code = _parse_int(meta.get("exit_code", 0))
    except (TypeError, ValueError):
        exit_code = 0
    config_payload = _build_suite_config_payload(meta)
    replace = _is_replace_flag(meta)
    existing = results.get_suite(suite_run_id)
    if existing is not None:
        if not replace:
            raise RegistryAppError(
                "conflict",
                "suite result already exists",
                http_status=409,
            )
        if not _can_overwrite(existing.uploaded_by, auth):
            raise RegistryAppError("not_found", "suite not found", http_status=404)
        results.delete_suite(suite_run_id)
        gc_suite_blob(results, blobs, existing.blob_digest)
    eval_digest = str(meta.get("eval_digest") or "")
    bound_kind, bound_ids = bound_task_ids(
        packages,
        blobs,
        access,
        dataset_id,
        dataset_version,
        auth=auth,
        eval_digest=eval_digest or None,
    )
    digest = task_set_digest(bound_ids) if bound_ids else ""
    complete = suite_is_complete(bound_task_ids=bound_ids, task_refs=task_refs)
    row = SuiteResultRow(
        suite_run_id=suite_run_id,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        visibility=visibility,
        pass_rate=pass_rate,
        mean_score=mean_score,
        metrics_json=json.dumps(metrics, sort_keys=True),
        tasks_json=json.dumps(task_refs, sort_keys=True),
        agent_label=str(meta.get("agent_label") or ""),
        model_label=str(meta.get("model_label") or ""),
        blob_digest=blob_digest,
        size=size,
        exit_code=exit_code,
        created_at=now(),
        config_json=json.dumps(config_payload, sort_keys=True),
        uploaded_by=auth.user_id or "",
        complete=complete,
        bound_kind=bound_kind,
        task_set_digest=digest,
    )
    try:
        blobs.put_if_absent(blob_digest, archive, prefix="suite-results")
        results.insert_suite(row)
    except ValueError as exc:
        raise RegistryAppError(
            "conflict",
            "suite result already exists",
            http_status=409,
        ) from exc
    payload = suite_to_dict(row)
    if existing is not None and replace:
        payload["replaced"] = True
    return payload


def append_suite_slot(
    results: ResultStoreProtocol,
    packages: PackageStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    body: Mapping[str, object],
    auth: TokenInfo,
) -> dict[str, Any]:
    """Point one scoring slot at a new uploaded Attempt; keep previous[] + old blobs."""
    if body.get("replace") is not None:
        raise RegistryAppError(
            "invalid_request",
            "slot append must not use replace",
            http_status=400,
        )
    existing = results.get_suite(suite_run_id)
    if existing is None or not _can_overwrite(existing.uploaded_by, auth):
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    if "pass" in body or "verdict" in body or body.get("suite_pass") is not None:
        raise RegistryAppError(
            "invalid_request",
            "suite-level PASS/verdict fields are not accepted",
            http_status=400,
        )
    task_id = str(body.get("task_id") or "").strip()
    new_run_id = str(body.get("run_id") or "").strip()
    if not task_id or not new_run_id:
        raise RegistryAppError(
            "invalid_request",
            "task_id and run_id required",
            http_status=400,
        )
    try:
        attempt_index = _parse_int(body.get("attempt_index") or 0)
    except (TypeError, ValueError) as exc:
        raise RegistryAppError(
            "invalid_request",
            "attempt_index must be an integer ≥ 0",
            http_status=400,
        ) from exc
    if attempt_index < 0:
        raise RegistryAppError(
            "invalid_request",
            "attempt_index must be an integer ≥ 0",
            http_status=400,
        )
    attempt = results.get_attempt(new_run_id)
    if attempt is None:
        raise RegistryAppError("invalid_request", "run_id is missing", http_status=400)
    if attempt.suite_run_id and attempt.suite_run_id != suite_run_id:
        raise RegistryAppError(
            "invalid_request",
            "run_id belongs to another suite",
            http_status=400,
        )
    if attempt.dataset_id and attempt.dataset_id != existing.dataset_id:
        raise RegistryAppError(
            "invalid_request",
            "run_id dataset_id does not match the suite",
            http_status=400,
        )
    incoming_fp = str(body.get("config_fingerprint") or "").strip()
    try:
        stored_cfg = json.loads(existing.config_json or "{}")
    except (json.JSONDecodeError, TypeError):
        stored_cfg = {}
    stored_fp = (
        str(stored_cfg.get("config_fingerprint") or "").strip()
        if isinstance(stored_cfg, dict)
        else ""
    )
    if incoming_fp and stored_fp and incoming_fp != stored_fp:
        raise RegistryAppError(
            "invalid_request",
            "replace-slot requires the same config_fingerprint / job overlay",
            http_status=400,
        )
    task_refs = body.get("task_refs")
    if not isinstance(task_refs, list) or not task_refs:
        raise RegistryAppError("invalid_request", "task_refs required", http_status=400)
    hit: Mapping[str, object] | None = None
    for raw in task_refs:
        if isinstance(raw, Mapping) and str(raw.get("task_id") or "") == task_id:
            hit = raw
            break
    if hit is None:
        raise RegistryAppError(
            "invalid_request",
            f"task_refs missing task {task_id}",
            http_status=400,
        )
    current_ids = _current_run_ids(hit)
    if new_run_id not in current_ids:
        raise RegistryAppError(
            "invalid_request",
            "task_refs current pointer must be the new run_id",
            http_status=400,
        )
    try:
        old_refs = json.loads(existing.tasks_json)
    except (json.JSONDecodeError, TypeError):
        old_refs = []
    old_hit: Mapping[str, object] | None = None
    if isinstance(old_refs, list):
        for raw in old_refs:
            if isinstance(raw, Mapping) and str(raw.get("task_id") or "") == task_id:
                old_hit = raw
                break
    if old_hit is not None:
        dropped = _current_run_ids(old_hit) - current_ids
        prev_ids = _previous_run_ids(hit)
        if dropped and not dropped <= prev_ids:
            raise RegistryAppError(
                "invalid_request",
                "previous[] must keep the outgoing current",
                http_status=400,
            )
    metrics, pass_rate, mean_score = _parse_suite_metrics(body)
    try:
        exit_code = _parse_int(body.get("exit_code", existing.exit_code))
    except (TypeError, ValueError):
        exit_code = existing.exit_code
    stored_eval_digest = (
        str(stored_cfg.get("eval_digest") or "").strip() if isinstance(stored_cfg, dict) else ""
    )
    _bound_kind, bound_ids = bound_task_ids(
        packages,
        blobs,
        access,
        existing.dataset_id,
        existing.dataset_version,
        auth=auth,
        eval_digest=stored_eval_digest or None,
    )
    complete = suite_is_complete(bound_task_ids=bound_ids, task_refs=task_refs)
    row = results.update_suite_slot(
        suite_run_id,
        pass_rate=pass_rate,
        mean_score=mean_score,
        metrics_json=json.dumps(metrics, sort_keys=True),
        tasks_json=json.dumps(task_refs, sort_keys=True),
        exit_code=exit_code,
        complete=complete,
    )
    payload = suite_to_dict(row)
    payload["amended"] = True
    return payload
