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
from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.evidence.index import EvidenceIndex, IndexedAttempt
from ageval.evidence.locators import (
    default_suite_runs_root,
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


def evidence_index(dataset_root: Path | str) -> EvidenceIndex:
    return EvidenceIndex(Path(dataset_root).expanduser().resolve(strict=False))


def suite_metrics_projector(
    summary: Mapping[str, object],
) -> tuple[Mapping[str, object], list[dict[str, object]]]:
    metrics, refs = suite_document.metrics_and_refs(dict(summary))
    return metrics, [dict(ref) for ref in refs]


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


def iter_attempt_dirs(dataset_root: Path, *, manifest: Any = None) -> list[tuple[str, Path]]:
    root = dataset_root.expanduser().resolve(strict=False)
    man = manifest
    if man is None:
        with contextlib.suppress(ConfigError):
            man = load_dataset_manifest(root)
    rows = evidence_index(root).list_attempts(manifest=man)
    return [(row.run_id, (root / row.rel_path).resolve(strict=False)) for row in rows]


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


def overlay_from_indexed_attempt(
    base_overlay: Mapping[str, object] | None,
    attempt: IndexedAttempt | None,
) -> dict[str, object] | None:
    """Fallback overlay from an indexed Attempt lock when suite overlay is absent."""
    overlay: dict[str, object] | None = (
        dict(base_overlay) if isinstance(base_overlay, Mapping) else None
    )
    if environment_from_overlay(overlay):
        return overlay
    profiles = overlay.get("agent_profiles") if isinstance(overlay, dict) else None
    if isinstance(profiles, dict) and profiles:
        return overlay
    if attempt is None:
        return overlay
    lock_overlay = dict(attempt.job_overlay) if isinstance(attempt.job_overlay, dict) else None
    env = environment_from_overlay(lock_overlay) or attempt.environment
    if lock_overlay is not None:
        if env and not environment_from_overlay(lock_overlay):
            return {**lock_overlay, "environment": env}
        return lock_overlay
    if env:
        return {"environment": env}
    return overlay


def overlay_from_job_summary(
    summary: Mapping[str, Any],
    *,
    dataset_root: Path,
    index: EvidenceIndex | None = None,
) -> dict[str, Any] | None:
    """Suite overlay, else the Attempt lock written from profiles.yaml."""
    raw_overlay = summary.get("job_overlay")
    overlay: dict[str, Any] | None = raw_overlay if isinstance(raw_overlay, dict) else None
    if environment_from_overlay(overlay):
        return overlay
    profiles = overlay.get("agent_profiles") if isinstance(overlay, dict) else None
    if isinstance(profiles, dict) and profiles:
        return overlay
    rid = first_run_id(summary)
    if not rid:
        return overlay
    idx = index if index is not None else evidence_index(dataset_root)
    return overlay_from_indexed_attempt(overlay, idx.get_attempt(rid))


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


def started_from_run_dir(
    dataset_root: Path,
    run_id: str,
    *,
    attempt_cache: Mapping[str, IndexedAttempt] | None = None,
) -> str | None:
    try:
        rid = safe_id_segment(run_id, field="run_id")
    except ConfigError:
        return None
    attempt = (
        attempt_cache.get(rid)
        if attempt_cache is not None
        else evidence_index(dataset_root).get_attempt(rid)
    )
    if attempt is not None and attempt.started_at:
        return attempt.started_at
    return None


def _clock_from_indexed_attempt(attempt: IndexedAttempt | None) -> AttemptClock | None:
    if attempt is None or attempt.duration_ms is None:
        return None
    clock: AttemptClock = {"duration_ms": float(attempt.duration_ms)}
    if attempt.started_at:
        clock["started_at"] = attempt.started_at
    if attempt.finished_at:
        clock["finished_at"] = attempt.finished_at
    return clock


def attempt_clock(
    root: Path,
    run_id: str,
    *,
    attempt_cache: Mapping[str, IndexedAttempt] | None = None,
) -> AttemptClock | None:
    """One Attempt's phase clock: ``duration_ms``, and stamps when sealed."""
    text = str(run_id or "").strip()
    if not text:
        return None
    attempt = (
        attempt_cache.get(text)
        if attempt_cache is not None
        else evidence_index(root).get_attempt(text)
    )
    return _clock_from_indexed_attempt(attempt)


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


def task_timing(
    root: Path,
    run_ids: list[str],
    fallback: object,
    *,
    attempt_cache: Mapping[str, IndexedAttempt] | None = None,
) -> TaskTiming:
    """Mean Attempt duration, plus the finish stamp the pace board orders on."""
    cache = attempt_cache
    if cache is None and len(run_ids) > 1:
        cache = evidence_index(root).get_attempts_by_ids(run_ids)
    clocks = [
        clock
        for rid in run_ids
        if (clock := attempt_clock(root, rid, attempt_cache=cache)) is not None
    ]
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
    idx = evidence_index(root)
    suite = idx.get_suite(job_id)
    if suite is not None and suite.has_summary:
        if not suite.summary_valid:
            load_summary(suite_root(root) / job_id / "summary.json")
        return dict(suite.job_overlay) if isinstance(suite.job_overlay, dict) else None
    attempt = idx.get_attempt(job_id)
    if attempt is not None:
        return dict(attempt.job_overlay) if isinstance(attempt.job_overlay, dict) else None
    return None
