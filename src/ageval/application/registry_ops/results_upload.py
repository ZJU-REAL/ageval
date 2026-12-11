"""Upload Attempt, Suite, and amended Suite-slot results to the Registry."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ageval.application.registry_ops.results_inspect import (
    AppendSlotResult,
    attempt_job_fields,
    coerce_suite_scores,
    config_fields_from_summary,
    eval_digest_from_locks,
    load_suite_summary,
    read_run_meta,
    refuse_in_progress_snapshot,
    resolve_suite_dir,
    run_ids_from_task_refs,
    suite_metrics_and_refs,
)
from ageval.application.suite.suite_usage import merge_suite_usage
from ageval.config.errors import ConfigError
from ageval.evidence.identity import dataset_identity
from ageval.evidence.locators import default_runs_root, resolve_attempt_run_dir
from ageval.registry.client import RegistryError
from ageval.registry.resolve import resolve_dataset_root
from ageval.registry.results_archive import build_attempt_archive, build_suite_archive

ClientFactory = Callable[..., Any]


def upload_attempt_result(
    client_factory: ClientFactory,
    dataset_root: Path,
    *,
    run_id: str,
    public: bool = False,
    suite_run_id: str | None = None,
    registry_url: str | None = None,
    allow_existing: bool = False,
    replace: bool = False,
) -> dict[str, Any]:
    """Pack ``.ageval/runs/<run_id>`` and POST to results store."""
    if replace and allow_existing:
        raise ConfigError(
            "invalid_request",
            "replace and allow_existing are mutually exclusive",
            location="registry",
        )
    root = dataset_root.expanduser().resolve(strict=False)
    run_dir = resolve_attempt_run_dir(root, run_id)
    meta = read_run_meta(run_dir)
    archive_bytes, blob_digest, size = build_attempt_archive(
        run_dir,
        run_id=run_id,
        keep_vendor_raw=bool(meta.get("keep_vendor_raw")),
    )
    job = attempt_job_fields(run_dir, meta)
    dataset_id = job["dataset_id"]
    dataset_version = job["dataset_version"]
    task_id = job["task_id"]
    lock_digest = str(meta.get("lock_digest") or meta.get("digest") or "")
    status = str(meta.get("status") or meta.get("verdict") or meta.get("outcome") or "")
    suite_link = (suite_run_id or str(meta.get("suite_run_id") or "")).strip() or None

    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    with tempfile.TemporaryDirectory(prefix="ageval-att-") as tmp:
        archive = Path(tmp) / "attempt.tar.gz"
        archive.write_bytes(archive_bytes)
        try:
            info = client.upload_attempt(
                run_id=run_id,
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                task_id=task_id,
                lock_digest=lock_digest,
                status=status,
                visibility="public" if public else "private",
                blob_digest=blob_digest,
                size=size,
                archive=archive,
                suite_run_id=suite_link,
                replace=replace,
                environment=job["environment"] or None,
                agent_label=job["agent_label"] or None,
                model_label=job["model_label"] or None,
                score=job["score"],
                error=meta.get("error"),
                limit=meta.get("limit") if isinstance(meta.get("limit"), str) else None,
                fork=meta.get("fork") if isinstance(meta.get("fork"), dict) else None,
                replay=meta.get("replay") if isinstance(meta.get("replay"), dict) else None,
            )
        except RegistryError as exc:
            if allow_existing and (
                exc.code == "conflict" or (exc.status == 409) or "already exists" in exc.message
            ):
                return {
                    "ok": True,
                    "already_exists": True,
                    "run_id": run_id,
                    "dataset_id": dataset_id,
                    "dataset_version": dataset_version,
                    "blob_digest": blob_digest,
                    "size": size,
                    "visibility": "public" if public else "private",
                    "status": status,
                    "suite_run_id": suite_link,
                }
            raise ConfigError(exc.code, exc.message, location="registry") from exc

    out: dict[str, Any] = {
        "ok": True,
        "already_exists": False,
        "run_id": info.get("run_id", run_id),
        "dataset_id": info.get("dataset_id", dataset_id),
        "dataset_version": info.get("dataset_version", dataset_version),
        "blob_digest": info.get("blob_digest", blob_digest),
        "size": info.get("size", size),
        "visibility": info.get("visibility", "private"),
        "status": info.get("status", status),
    }
    if info.get("replaced"):
        out["replaced"] = True
    if suite_link:
        out["suite_run_id"] = info.get("suite_run_id", suite_link)
    elif info.get("suite_run_id"):
        out["suite_run_id"] = info["suite_run_id"]
    return out


def _verify_local_attempt_dirs(root: Path, run_ids: list[str]) -> None:
    missing: list[str] = []
    for rid in run_ids:
        try:
            resolve_attempt_run_dir(root, rid)
        except ConfigError:
            missing.append(rid)
    if missing:
        preview = ", ".join(missing[:8])
        more = f" (+{len(missing) - 8} more)" if len(missing) > 8 else ""
        raise ConfigError(
            "invalid_package",
            (f"--with-attempts: missing local run dir(s) under .ageval/runs/ for: {preview}{more}"),
            location=str(default_runs_root(root)),
        )


def _annotate_uploaded_refs(
    refs: object, attempt_uploads: list[dict[str, Any]]
) -> list[object] | None:
    if not isinstance(refs, list):
        return None
    uploaded_ids = {
        str(a.get("run_id")) for a in attempt_uploads if a.get("ok") and a.get("run_id")
    }
    enriched: list[object] = []
    for ref in refs:
        if not isinstance(ref, dict):
            enriched.append(ref)
            continue
        item = dict(ref)
        rid = str(item.get("run_id") or "").strip()
        item["has_attempt_content"] = bool(rid and rid in uploaded_ids)
        enriched.append(item)
    return enriched


def upload_suite_result(
    client_factory: ClientFactory,
    dataset_root: Path | str,
    *,
    suite_run_id: str,
    public: bool = False,
    agent_label: str = "",
    model_label: str = "",
    with_attempts: bool = False,
    registry_url: str | None = None,
    replace: bool = False,
    attempt_uploader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Pack ``.ageval/suite-runs/<id>`` and POST suite result to results store."""
    root = resolve_dataset_root(dataset_root)
    suite_dir = resolve_suite_dir(root, suite_run_id)
    summary = load_suite_summary(suite_dir)
    refuse_in_progress_snapshot(summary, suite_dir, suite_run_id)

    metrics, task_refs = suite_metrics_and_refs(summary)
    usage_probe = dict(summary)
    usage_probe["task_refs"] = task_refs
    metrics = merge_suite_usage(metrics, usage_probe, root)
    if metrics.get("usage") != (summary.get("metrics") or {}).get("usage"):
        summary["metrics"] = metrics
        (suite_dir / "summary.json").write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    pass_rate, mean_score, exit_code = coerce_suite_scores(metrics, summary)
    dataset_id, dataset_version = dataset_identity(
        summary, location=str(suite_dir / "summary.json")
    )

    run_ids = run_ids_from_task_refs(task_refs) if with_attempts else []
    if with_attempts:
        _verify_local_attempt_dirs(root, run_ids)

    config_proj = config_fields_from_summary(summary)
    overlay = config_proj.get("job_overlay")
    if isinstance(overlay, dict):
        from ageval.agents.refs import package_root_from_agent_ref
        from ageval.config.overlay_files import assert_job_overlay_files

        assert_job_overlay_files(root, overlay, resolve_agent_root=package_root_from_agent_ref)

    archive_bytes, blob_digest, size = build_suite_archive(suite_dir, suite_run_id=suite_run_id)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    with tempfile.TemporaryDirectory(prefix="ageval-suite-") as tmp:
        archive = Path(tmp) / "suite.tar.gz"
        archive.write_bytes(archive_bytes)
        try:
            info = client.upload_suite(
                suite_run_id=suite_run_id,
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                visibility="public" if public else "private",
                pass_rate=pass_rate,
                mean_score=mean_score,
                metrics=dict(metrics),
                task_refs=list(task_refs),
                agent_label=agent_label or str(summary.get("agent_label") or ""),
                model_label=model_label or str(summary.get("model_label") or ""),
                exit_code=exit_code,
                blob_digest=blob_digest,
                size=size,
                archive=archive,
                config_fingerprint=config_proj.get("config_fingerprint"),
                config_homogeneous=config_proj.get("config_homogeneous"),
                actors_summary=list(config_proj.get("actors_summary") or []),
                job_overlay=config_proj.get("job_overlay")
                if isinstance(config_proj.get("job_overlay"), dict)
                else None,
                plugins=list(config_proj.get("plugins") or [])
                if isinstance(config_proj.get("plugins"), list)
                else None,
                replace=replace,
                eval_digest=eval_digest_from_locks(root, list(task_refs)),
            )
        except RegistryError as exc:
            raise ConfigError(exc.code, exc.message, location="registry") from exc

    out: dict[str, Any] = {
        "ok": True,
        "suite_run_id": info.get("suite_run_id", suite_run_id),
        "dataset_id": info.get("dataset_id", dataset_id),
        "dataset_version": info.get("dataset_version", dataset_version),
        "pass_rate": info.get("pass_rate", pass_rate),
        "mean_score": info.get("mean_score", mean_score),
        "metrics": info.get("metrics", metrics),
        "task_refs": info.get("task_refs", task_refs),
        "blob_digest": info.get("blob_digest", blob_digest),
        "size": info.get("size", size),
        "visibility": info.get("visibility", "private"),
        "note": info.get("note", "per-task evaluator verdicts only; no suite-level PASS"),
    }
    if info.get("replaced"):
        out["replaced"] = True
    for key in (
        "config_fingerprint",
        "config_homogeneous",
        "actors_summary",
        "job_overlay",
        "plugins",
    ):
        if key in info:
            out[key] = info[key]
        elif key in config_proj:
            out[key] = config_proj[key]

    if with_attempts:
        upload_one = attempt_uploader or (
            lambda r, **kw: upload_attempt_result(client_factory, r, **kw)
        )
        attempt_uploads = [
            upload_one(
                root,
                run_id=rid,
                public=public,
                suite_run_id=suite_run_id,
                registry_url=registry_url,
                allow_existing=not replace,
                replace=replace,
            )
            for rid in run_ids
        ]
        out["with_attempts"] = True
        out["attempts"] = attempt_uploads
        out["attempts_uploaded"] = sum(
            1 for a in attempt_uploads if a.get("ok") and not a.get("already_exists")
        )
        out["attempts_existing"] = sum(1 for a in attempt_uploads if a.get("already_exists"))
        out["attempts_total"] = len(attempt_uploads)
        enriched = _annotate_uploaded_refs(out.get("task_refs"), attempt_uploads)
        if enriched is not None:
            out["task_refs"] = enriched
    return out


def _resolve_slot_run_id(
    summary: Mapping[str, Any],
    hit: Mapping[str, object],
    *,
    task_id: str,
    run_id: str | None,
    attempt_index: int,
) -> str:
    current = (run_id or "").strip()
    if not current:
        for raw in summary.get("attempts") or []:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("task_id") or "") != task_id:
                continue
            idx = raw.get("attempt_index")
            if not isinstance(idx, int) or isinstance(idx, bool):
                idx = 0
            if idx != attempt_index:
                continue
            current = str(raw.get("run_id") or "").strip()
            break
        if not current:
            ids = hit.get("attempt_run_ids")
            if isinstance(ids, list) and 0 <= attempt_index < len(ids):
                current = str(ids[attempt_index] or "").strip()
        if not current:
            current = str(hit.get("run_id") or "").strip()
    if not current:
        raise ConfigError(
            "suite_replace_slot_missing",
            f"no current run_id for {task_id}[{attempt_index}]",
            location="--run",
        )
    current_ids = {str(hit.get("run_id") or "").strip()}
    extra = hit.get("attempt_run_ids")
    if isinstance(extra, list):
        current_ids.update(str(x).strip() for x in extra if x is not None)
    if current not in current_ids:
        raise ConfigError(
            "invalid_request",
            "--run must be the local current pointer for that slot",
            location="--run",
        )
    return current


def _collect_slot_upload_ids(
    root: Path, hit: Mapping[str, object], current: str, *, with_attempts: bool
) -> list[str]:
    upload_ids = [current]
    if not with_attempts:
        return upload_ids
    prev = hit.get("previous")
    if not isinstance(prev, list):
        return upload_ids
    for item in prev:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("run_id") or "").strip()
        if rid and rid not in upload_ids:
            try:
                resolve_attempt_run_dir(root, rid)
            except ConfigError:
                continue
            upload_ids.append(rid)
    return upload_ids


def append_suite_slot_result(
    client_factory: ClientFactory,
    dataset_root: Path | str,
    *,
    suite_run_id: str,
    task_id: str,
    run_id: str | None = None,
    attempt_index: int = 0,
    public: bool = False,
    with_attempts: bool = False,
    registry_url: str | None = None,
    attempt_uploader: Callable[..., dict[str, Any]] | None = None,
) -> AppendSlotResult:
    """Upload one new Attempt and PATCH that slot onto an existing suite."""
    root = resolve_dataset_root(dataset_root)
    suite_dir = resolve_suite_dir(root, suite_run_id)
    summary = load_suite_summary(suite_dir)
    refuse_in_progress_snapshot(summary, suite_dir, suite_run_id)
    metrics, task_refs = suite_metrics_and_refs(summary)
    tid = task_id.strip()
    hit = next((ref for ref in task_refs if str(ref.get("task_id") or "") == tid), None)
    if hit is None:
        raise ConfigError(
            "suite_replace_slot_missing",
            f"local suite has no task_ref for {tid}",
            location="--task",
        )
    current = _resolve_slot_run_id(
        summary, hit, task_id=tid, run_id=run_id, attempt_index=attempt_index
    )
    resolve_attempt_run_dir(root, current)

    upload_ids = _collect_slot_upload_ids(root, hit, current, with_attempts=with_attempts)
    upload_one = attempt_uploader or (
        lambda r, **kw: upload_attempt_result(client_factory, r, **kw)
    )
    attempt_uploads = [
        upload_one(
            root,
            run_id=rid,
            public=public,
            suite_run_id=suite_run_id,
            registry_url=registry_url,
            allow_existing=True,
            replace=False,
        )
        for rid in upload_ids
    ]

    pass_rate, mean_score, exit_code = coerce_suite_scores(metrics, summary)
    config_proj = config_fields_from_summary(summary)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        info = client.append_suite_slot(
            suite_run_id=suite_run_id,
            task_id=tid,
            run_id=current,
            attempt_index=attempt_index,
            task_refs=list(task_refs),
            metrics=dict(metrics),
            pass_rate=pass_rate,
            mean_score=mean_score,
            exit_code=exit_code,
            config_fingerprint=config_proj.get("config_fingerprint"),
        )
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc

    return {
        "ok": True,
        "appended": True,
        "suite_run_id": info.get("suite_run_id", suite_run_id),
        "task_id": tid,
        "run_id": current,
        "attempt_index": attempt_index,
        "pass_rate": info.get("pass_rate", pass_rate),
        "mean_score": info.get("mean_score", mean_score),
        "metrics": info.get("metrics", metrics),
        "task_refs": info.get("task_refs", task_refs),
        "amended": True,
        "note": info.get("note", "per-task evaluator verdicts only; no suite-level PASS"),
        "attempts": attempt_uploads,
    }
