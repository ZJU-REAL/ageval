"""Local Attempt/Suite result inspection and shared validation helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from ageval.application.suite import document as suite_document
from ageval.config.errors import ConfigError
from ageval.evidence.identity import dataset_identity
from ageval.evidence.locators import (
    default_suite_runs_root,
    resolve_attempt_run_dir,
)


class AttemptJobFields(TypedDict):
    """Labels Hub Jobs needs for a standalone Attempt."""

    task_id: str
    dataset_id: str
    dataset_version: str
    environment: str
    agent_label: str
    model_label: str
    score: float | None


class AttemptDownloadResult(TypedDict):
    ok: bool
    run_id: str
    dataset_id: Any
    blob_digest: Any
    out: str
    meta: Any


class ItemsListResult(TypedDict):
    ok: bool
    items: list[Any]
    count: int


class SuiteListResult(TypedDict):
    ok: bool
    items: list[Any]
    count: int
    source: str


class ExportProfilesResult(TypedDict):
    ok: bool
    suite_run_id: str
    profiles_path: str
    job_overlay: dict[str, object]
    source: Any
    note: str


class ShareResultPayload(TypedDict):
    ok: bool
    result_kind: str
    result_id: str
    shares: list[dict[str, object]]
    count: int


class UnshareResultPayload(TypedDict):
    ok: bool
    result_kind: str
    result_id: str
    unshared: list[dict[str, object]]
    count: int


class SnapshotStatusResult(TypedDict):
    ok: bool
    shared: bool
    suite_run_id: str
    run_id: str
    token: NotRequired[str]
    path: NotRequired[Any]
    url: NotRequired[str]
    mode: NotRequired[str]


class RevokeSnapshotResult(TypedDict):
    ok: bool
    kind: str
    token: str
    revoked: bool
    shared: NotRequired[bool]
    suite_run_id: NotRequired[Any]
    run_id: NotRequired[str]


class AppendSlotResult(TypedDict):
    ok: bool
    appended: bool
    suite_run_id: Any
    task_id: str
    run_id: str
    attempt_index: int
    pass_rate: Any
    mean_score: Any
    metrics: Any
    task_refs: Any
    amended: bool
    note: Any
    attempts: list[Any]


def require_result_kind(result_kind: str) -> None:
    if result_kind not in {"attempt", "suite"}:
        raise ConfigError(
            "invalid_request",
            "result_kind must be attempt or suite",
            location="registry",
        )


def eval_digest_from_locks(root: Path, task_refs: Sequence[object]) -> str | None:
    """First ``eval_digest`` recorded in an Attempt lock of this suite."""
    run_ids: list[str] = []
    for ref in task_refs:
        if isinstance(ref, dict) and ref.get("run_id"):
            run_ids.append(str(ref["run_id"]))
    for rid in run_ids:
        try:
            run_dir = resolve_attempt_run_dir(root, rid)
        except ConfigError:
            continue
        lock_path = run_dir / "lock.json"
        if not lock_path.is_file():
            continue
        try:
            loaded = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(loaded, dict) and loaded.get("eval_digest"):
            return str(loaded["eval_digest"])
    return None


def attempt_job_fields(run_dir: Path, meta: Mapping[str, object]) -> AttemptJobFields:
    """Labels Hub Jobs needs for a standalone Attempt (not a suite row)."""
    from ageval.config.profiles import display_labels_from_overlay, environment_from_overlay

    lock: dict[str, Any] = {}
    lock_path = run_dir / "lock.json"
    if lock_path.is_file():
        try:
            loaded = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            loaded = None
        if isinstance(loaded, dict):
            lock = loaded
    overlay = lock.get("job_overlay") if isinstance(lock.get("job_overlay"), dict) else None
    environment = ""
    for raw in (
        lock.get("environment"),
        meta.get("kind"),
        environment_from_overlay(overlay),
    ):
        if isinstance(raw, str) and raw.strip():
            environment = raw.strip()
            break
    agent_label, model_label = display_labels_from_overlay(overlay)
    task_id = str(meta.get("task_id") or lock.get("task_id") or "").strip()
    raw_score = meta.get("score")
    score = (
        None
        if isinstance(raw_score, bool) or not isinstance(raw_score, int | float)
        else float(raw_score)
    )
    dataset_id, dataset_version = dataset_identity(lock, location=str(lock_path))
    return {
        "task_id": task_id,
        "dataset_id": dataset_id,
        "dataset_version": dataset_version,
        "environment": environment,
        "agent_label": agent_label,
        "model_label": model_label,
        "score": score,
    }


def read_run_meta(run_dir: Path) -> dict[str, Any]:
    from ageval.evidence.attempt_record import read_attempt_result

    meta: dict[str, Any] = {}
    result = read_attempt_result(run_dir)
    if result:
        meta.update(result)
    for name in ("status.json", "summary.json"):
        path = run_dir / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            meta.update(data)
    return meta


def resolve_suite_dir(dataset_root: Path, suite_run_id: str) -> Path:
    root = dataset_root.expanduser().resolve(strict=False)
    candidate = default_suite_runs_root(root) / suite_run_id
    if candidate.is_dir():
        return candidate
    raise ConfigError(
        "invalid_package",
        f"suite directory not found: {candidate}",
        location=str(candidate),
    )


def load_suite_summary(suite_dir: Path) -> dict[str, Any]:
    return suite_document.load_summary_file(
        suite_dir / "summary.json",
        missing_code="invalid_package",
        invalid_code="invalid_package",
    )


def refuse_in_progress_snapshot(
    summary: dict[str, Any], suite_dir: Path, suite_run_id: str
) -> None:
    suite_document.refuse_in_progress_snapshot(
        summary, suite_dir=suite_dir, suite_run_id=suite_run_id
    )


def suite_metrics_and_refs(
    summary: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return suite_document.metrics_and_refs(summary)


def coerce_suite_scores(
    metrics: Mapping[str, Any], summary: Mapping[str, Any]
) -> tuple[float, float, int]:
    try:
        pass_rate = float(metrics.get("pass_rate", 0.0))
        mean_score = float(metrics.get("mean_score", 0.0))
    except (TypeError, ValueError):
        pass_rate = 0.0
        mean_score = 0.0
    try:
        exit_code = int(summary.get("exit_code", 0))
    except (TypeError, ValueError):
        exit_code = 0
    return pass_rate, mean_score, exit_code


def config_fields_from_summary(summary: Mapping[str, object]) -> dict[str, Any]:
    """Project #42/#59 config fingerprint + job_overlay (absent on legacy summaries)."""
    actors = summary.get("actors_summary")
    if not isinstance(actors, list):
        actors = []
    out: dict[str, Any] = {
        "actors_summary": [a for a in actors if isinstance(a, dict)],
    }
    fp = summary.get("config_fingerprint")
    if isinstance(fp, str) and fp.strip():
        out["config_fingerprint"] = fp.strip()
    if "config_homogeneous" in summary:
        out["config_homogeneous"] = bool(summary.get("config_homogeneous"))
    # #59 secret-free job binding for Hub rehydrate (locators only).
    overlay = summary.get("job_overlay")
    if isinstance(overlay, dict) and overlay:
        out["job_overlay"] = overlay
    plugins = summary.get("plugins")
    if isinstance(plugins, list) and plugins:
        out["plugins"] = [p for p in plugins if isinstance(p, dict)]
    return out


def local_suite_item(summary: dict[str, Any], *, suite_dir: Path) -> dict[str, Any]:
    metrics, task_refs = suite_metrics_and_refs(summary)
    item: dict[str, Any] = {
        "suite_run_id": summary.get("suite_run_id") or suite_dir.name,
        "dataset_id": summary.get("dataset_id"),
        "dataset_version": summary.get("dataset_version"),
        "visibility": "local",
        "pass_rate": metrics.get("pass_rate"),
        "mean_score": metrics.get("mean_score"),
        "metrics": metrics,
        "task_refs": task_refs,
        "agent_label": summary.get("agent_label") or "",
        "model_label": summary.get("model_label") or "",
        "exit_code": summary.get("exit_code"),
        "summary_path": str(suite_dir / "summary.json"),
        "source": "local",
        "note": "per-task evaluator verdicts only; no suite-level PASS",
    }
    item.update(config_fields_from_summary(summary))
    return item


def run_ids_from_task_refs(task_refs: Sequence[Mapping[str, object]]) -> list[str]:
    """Unique non-empty run_ids from suite task_refs (stable order).

    Prefers ``attempt_run_ids`` (all k samples) when present so
    ``--with-attempts`` can upload the full multi-attempt set (#60 A3).
    Falls back to the primary ``run_id`` per task.
    """
    seen: set[str] = set()
    out: list[str] = []

    def _add(raw: object) -> None:
        if raw is None:
            return
        text = str(raw).strip()
        if not text or text in seen:
            return
        seen.add(text)
        out.append(text)

    for ref in task_refs:
        ids = ref.get("attempt_run_ids")
        if isinstance(ids, list) and ids:
            for rid in ids:
                _add(rid)
        else:
            _add(ref.get("run_id"))
    return out
