"""On-disk scanning, metadata extraction, and phase-clock helpers for local Jobs."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from ageval.application.phase_timing import format_duration_ms
from ageval.application.suite import document as suite_document
from ageval.application.suite.suite_metrics import attempt_started_at
from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.evidence.locators import (
    default_runs_root,
    default_suite_runs_root,
    resolve_attempt_run_dir,
    resolve_evidence_root,
    safe_id_segment,
)


class AttemptClock(TypedDict):
    """One Attempt's phase clock. Stamps are present only when the seal wrote them."""

    duration_ms: float
    started_at: NotRequired[str]
    finished_at: NotRequired[str]


class TaskTiming(TypedDict):
    """Mean duration for a suite task row, plus the finish stamp the pace board orders on."""

    duration: str | None
    duration_ms: float | None
    finished_at: str | None


def suite_root(dataset_root: Path) -> Path:
    return default_suite_runs_root(dataset_root.expanduser().resolve(strict=False))


def read_json_object(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def load_summary(path: Path) -> dict[str, Any]:
    return suite_document.load_summary_file(
        path, missing_code="invalid_package", invalid_code="invalid_package"
    )


def load_progress(suite_dir: Path) -> dict[str, Any] | None:
    path = suite_dir / "progress.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def task_dicts(summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    return suite_document.task_rows(dict(summary))


def attempt_dicts(summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = summary.get("attempts")
    if not isinstance(raw, list):
        return []
    return [a for a in raw if isinstance(a, dict)]


def ensure_task_refs(summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    return suite_document.metrics_and_refs(dict(summary))[1]


def suite_run_ids(items: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for row in items:
        jid = str(row.get("job_id") or "")
        if jid:
            ids.add(jid)
    return ids


def run_ids_from_summary(summary: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    for ref in ensure_task_refs(summary):
        rid = str(ref.get("run_id") or "").strip()
        if rid:
            ids.add(rid)
        extra = ref.get("attempt_run_ids")
        if isinstance(extra, list):
            for item in extra:
                text = str(item or "").strip()
                if text:
                    ids.add(text)
    for task in task_dicts(summary):
        rid = str(task.get("run_id") or "").strip()
        if rid:
            ids.add(rid)
    for attempt in attempt_dicts(summary):
        rid = str(attempt.get("run_id") or "").strip()
        if rid:
            ids.add(rid)
    return ids


def referenced_run_ids(dataset_root: Path, suite_items: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    root = dataset_root.expanduser().resolve(strict=False)
    for row in suite_items:
        job_id = str(row.get("job_id") or "")
        if not job_id:
            continue
        try:
            summary = load_summary(suite_root(root) / job_id / "summary.json")
        except ConfigError:
            continue
        ids.update(run_ids_from_summary(summary))
    return ids


def iter_attempt_dirs(dataset_root: Path, *, manifest: Any = None) -> list[tuple[str, Path]]:
    root = dataset_root.expanduser().resolve(strict=False)
    found: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def _add(run_id: str, path: Path) -> None:
        if run_id in seen:
            return
        try:
            safe_id_segment(run_id, field="run_id")
        except ConfigError:
            return
        found.append((run_id, path))
        seen.add(run_id)

    db_runs = default_runs_root(root)
    if db_runs.is_dir():
        for child in db_runs.iterdir():
            if child.is_dir():
                _add(child.name, child)

    tasks_root_name = "tasks"
    man = manifest
    if man is None:
        with contextlib.suppress(ConfigError):
            man = load_dataset_manifest(root)
    if man is not None:
        tasks_root_name = man.tasks_root or "tasks"
    tasks_dir = root / tasks_root_name
    if tasks_dir.is_dir():
        for task_dir in tasks_dir.iterdir():
            if not task_dir.is_dir():
                continue
            local = default_runs_root(task_dir)
            if not local.is_dir():
                continue
            for child in local.iterdir():
                if child.is_dir():
                    _add(child.name, child)
    return found


def first_run_id(summary: Mapping[str, Any]) -> str | None:
    for ref in ensure_task_refs(summary):
        rid = ref.get("run_id")
        if isinstance(rid, str) and rid.strip():
            return rid.strip()
        ids = ref.get("attempt_run_ids")
        if isinstance(ids, list):
            for item in ids:
                if isinstance(item, str) and item.strip():
                    return item.strip()
    attempts = summary.get("attempts")
    if isinstance(attempts, list):
        for row in attempts:
            if not isinstance(row, dict):
                continue
            rid = row.get("run_id")
            if isinstance(rid, str) and rid.strip():
                return rid.strip()
    return None


def environment_from_overlay(overlay: Mapping[str, object] | None) -> str | None:
    if not isinstance(overlay, Mapping):
        return None
    raw = overlay.get("environment")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def environment_kind(lock: Mapping[str, object], result: Mapping[str, object]) -> str | None:
    """Box kind as written today: lock.environment, else result.kind."""
    for raw in (lock.get("environment"), result.get("kind")):
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    overlay = lock.get("job_overlay")
    return environment_from_overlay(overlay if isinstance(overlay, Mapping) else None)


def overlay_from_job_summary(
    summary: Mapping[str, Any], *, dataset_root: Path
) -> dict[str, Any] | None:
    """Suite overlay, else the Attempt lock written from profiles.yaml."""
    raw_overlay = summary.get("job_overlay")
    overlay: dict[str, Any] | None = raw_overlay if isinstance(raw_overlay, dict) else None
    if environment_from_overlay(overlay):
        return overlay
    profiles = overlay.get("agent_profiles") if isinstance(overlay, dict) else None
    if isinstance(profiles, dict) and profiles:
        return overlay
    from ageval.application.suite.suite_config_fingerprint import load_run_lock_doc

    lock = load_run_lock_doc(dataset_root, first_run_id(summary))
    if not isinstance(lock, dict):
        return overlay
    raw_lock_overlay = lock.get("job_overlay")
    lock_overlay: dict[str, Any] | None = (
        raw_lock_overlay if isinstance(raw_lock_overlay, dict) else None
    )
    env = environment_from_overlay(lock_overlay) or (
        str(lock["environment"]).strip()
        if isinstance(lock.get("environment"), str) and str(lock.get("environment")).strip()
        else None
    )
    if lock_overlay is not None:
        if env and not environment_from_overlay(lock_overlay):
            return {**lock_overlay, "environment": env}
        return lock_overlay
    if env:
        return {"environment": env}
    return overlay


def reasoning_effort_from_summary(summary: Mapping[str, Any]) -> str:
    from ageval.config.profiles import (
        join_display_names,
        reasoning_effort_from_overlay,
        reasoning_effort_from_profile,
    )

    overlay = summary.get("job_overlay")
    effort = reasoning_effort_from_overlay(overlay if isinstance(overlay, dict) else None)
    if effort:
        return effort
    actors = summary.get("actors_summary")
    if not isinstance(actors, list):
        return ""
    found: list[str] = []
    for raw in actors:
        if not isinstance(raw, dict):
            continue
        item = reasoning_effort_from_profile(raw)
        if item:
            found.append(item)
    return join_display_names(found)


def labels_from_lock(lock: Mapping[str, Any], result: Mapping[str, Any]) -> tuple[str, str]:
    """Prefer sealed result labels; else Core display_labels_from_overlay."""
    from ageval.config.profiles import display_labels_from_overlay

    agent = result.get("agent_label") or lock.get("agent_label")
    model = result.get("model_label") or lock.get("model_label")
    a = agent.strip() if isinstance(agent, str) else ""
    m = model.strip() if isinstance(model, str) else ""
    if a and m:
        return a, m
    overlay = lock.get("job_overlay") if isinstance(lock.get("job_overlay"), dict) else None
    derived_a, derived_m = display_labels_from_overlay(overlay)
    return a or derived_a, m or derived_m


def phase_timing(src: Mapping[str, object] | None) -> Mapping[str, object] | None:
    if not isinstance(src, Mapping):
        return None
    timing = src.get("phase_timing")
    return timing if isinstance(timing, Mapping) else None


def started_at(timing: Mapping[str, object] | None) -> str | None:
    if not isinstance(timing, Mapping):
        return None
    raw = timing.get("started_at")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def duration_label(timing: Mapping[str, object] | None) -> str | None:
    if not isinstance(timing, Mapping):
        return None
    total_ms = timing.get("total_ms")
    if isinstance(total_ms, int | float) and not isinstance(total_ms, bool):
        return format_duration_ms(float(total_ms))
    return None


def started_from_run_dir(dataset_root: Path, run_id: str) -> str | None:
    try:
        rid = safe_id_segment(run_id, field="run_id")
        evidence = resolve_evidence_root(dataset_root, rid, require_task_match=False)
    except ConfigError:
        return None
    for name in ("summary.json", "result.json"):
        data = read_json_object(evidence / name)
        if data is not None:
            started = attempt_started_at(data)
            if started:
                return started
    return None


def attempt_clock(root: Path, run_id: str) -> AttemptClock | None:
    """One Attempt's phase clock: ``duration_ms``, and stamps when sealed."""
    text = str(run_id or "").strip()
    if not text:
        return None
    try:
        run_dir = resolve_attempt_run_dir(root, text)
    except ConfigError:
        return None
    for name in ("summary.json", "result.json"):
        raw = read_json_object(run_dir / name)
        if raw is None:
            continue
        timing = raw.get("phase_timing")
        if not isinstance(timing, dict):
            result = raw.get("result")
            timing = result.get("phase_timing") if isinstance(result, dict) else None
        if not isinstance(timing, dict):
            continue
        total_ms = timing.get("total_ms")
        if not isinstance(total_ms, int | float) or isinstance(total_ms, bool):
            continue
        clock: AttemptClock = {"duration_ms": float(total_ms)}
        started = timing.get("started_at")
        if isinstance(started, str) and started.strip():
            clock["started_at"] = started.strip()
        finished = timing.get("finished_at")
        if isinstance(finished, str) and finished.strip():
            clock["finished_at"] = finished.strip()
        return clock
    return None


def latest_stamp(values: list[str]) -> str | None:
    best_value: str | None = None
    best_key: datetime | None = None
    for value in values:
        try:
            key = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            continue
        if best_key is None or key > best_key:
            best_key = key
            best_value = value
    return best_value


def task_timing(root: Path, run_ids: list[str], fallback: object) -> TaskTiming:
    """Mean Attempt duration, plus the finish stamp the pace board orders on."""
    clocks = [clock for rid in run_ids if (clock := attempt_clock(root, rid)) is not None]
    if clocks:
        duration_ms = sum(float(clock["duration_ms"]) for clock in clocks) / len(clocks)
        finished = [stamp for clock in clocks if (stamp := clock.get("finished_at"))]
        return {
            "duration": format_duration_ms(duration_ms),
            "duration_ms": duration_ms,
            "finished_at": latest_stamp(finished),
        }
    label = fallback.strip() if isinstance(fallback, str) and fallback.strip() else None
    return {"duration": label, "duration_ms": None, "finished_at": None}


def job_overlay_mapping(dataset_root: Path | str, job_id: str) -> dict[str, Any] | None:
    """Secret-free job_overlay from a suite summary or single-attempt lock."""
    root = Path(dataset_root).expanduser().resolve(strict=False)
    job_id = safe_id_segment(job_id, field="job_id")
    suite_summary = suite_root(root) / job_id / "summary.json"
    if suite_summary.is_file():
        summary = load_summary(suite_summary)
        overlay = summary.get("job_overlay")
        return overlay if isinstance(overlay, dict) else None
    for rid, evidence in iter_attempt_dirs(root):
        if rid != job_id:
            continue
        lock = read_json_object(evidence / "lock.json") or {}
        overlay = lock.get("job_overlay")
        return overlay if isinstance(overlay, dict) else None
    return None
