"""Suite and single-attempt job row aggregation and detail projection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ageval.application.local_jobs.display import commands_for
from ageval.application.local_jobs.scanning import (
    attempt_dicts,
    duration_label,
    ensure_task_refs,
    environment_from_overlay,
    environment_kind,
    evidence_index,
    labels_from_lock,
    load_progress,
    overlay_from_indexed_attempt,
    overlay_from_job_summary,
    phase_timing,
    read_json_object,
    reasoning_effort_from_summary,
    started_at,
    started_from_run_dir,
    suite_root,
    task_dicts,
    task_timing,
)
from ageval.application.phase_timing import format_duration_ms
from ageval.application.suite import document as suite_document
from ageval.config.errors import ConfigError
from ageval.evidence.identity import dataset_identity, dataset_ref
from ageval.evidence.index import EvidenceIndex, IndexedAttempt, IndexedSuite


def attempts_for_task(summary: Mapping[str, Any], task_id: str) -> list[dict[str, object]]:
    """This job's attempts for *task_id* (not other suite/single runs of the same task)."""
    rows: list[dict[str, object]] = [
        a
        for a in attempt_dicts(summary)
        if str(a.get("task_id") or "") == task_id and a.get("run_id")
    ]
    if rows:
        return rows
    for ref in ensure_task_refs(summary):
        if str(ref.get("task_id") or "") != task_id:
            continue
        ids = ref.get("attempt_run_ids")
        if isinstance(ids, list) and ids:
            pointed = str(ref.get("run_id") or "").strip()
            return [
                {
                    "task_id": task_id,
                    "run_id": str(rid).strip(),
                    "status": ref.get("status"),
                    "score": ref.get("score"),
                    "error": ref.get("error") if str(rid).strip() == pointed else None,
                    "limit": ref.get("limit") if str(rid).strip() == pointed else None,
                }
                for rid in ids
                if rid is not None and str(rid).strip()
            ]
        rid = str(ref.get("run_id") or "").strip()
        if rid:
            return [
                {
                    "task_id": task_id,
                    "run_id": rid,
                    "status": ref.get("status"),
                    "score": ref.get("score"),
                    "error": ref.get("error"),
                    "limit": ref.get("limit"),
                }
            ]
    return []


def previous_entries(
    ref: Mapping[str, object],
    attempt_rows: list[dict[str, object]],
    *,
    dataset_root: Path | None = None,
    attempt_cache: Mapping[str, IndexedAttempt] | None = None,
) -> list[dict[str, object]]:
    raw = ref.get("previous")
    items: list[dict[str, object]]
    if isinstance(raw, list) and raw:
        items = [dict(item) for item in raw if isinstance(item, dict)]
    else:
        items = []
        for row in attempt_rows:
            nested = row.get("previous")
            if not isinstance(nested, list):
                continue
            for item in nested:
                if isinstance(item, dict):
                    items.append(dict(item))
    if dataset_root is None:
        return items
    for item in items:
        if item.get("started_at"):
            continue
        rid = str(item.get("run_id") or "").strip()
        if not rid:
            continue
        started = started_from_run_dir(dataset_root, rid, attempt_cache=attempt_cache)
        if started:
            item["started_at"] = started
    return items


def planned_pending_rows(
    progress: Mapping[str, object] | None, settled_ids: set[str]
) -> list[dict[str, object]]:
    """Placeholder rows for planned task ids that have not settled yet."""
    if not isinstance(progress, Mapping):
        return []
    raw = progress.get("task_ids")
    if not isinstance(raw, list):
        return []
    raw_running = progress.get("running")
    running_ids = {
        str(item.get("task_id") or "")
        for item in (raw_running if isinstance(raw_running, list) else [])
        if isinstance(item, dict)
    }
    rows: list[dict[str, object]] = []
    for tid in raw:
        tid_s = str(tid or "").strip()
        if not tid_s or tid_s in settled_ids:
            continue
        rows.append(
            {
                "task_id": tid_s,
                "status": "RUNNING" if tid_s in running_ids else "PENDING",
                "score": None,
                "run_id": None,
                "attempt_run_ids": [],
                "previous": [],
                "attempts": [],
                "error": None,
                "limit": None,
                "exit_code": None,
                "n": None,
                "c": None,
            }
        )
    return rows


def in_progress_suite_row(
    progress: Mapping[str, Any],
    *,
    suite_dir: Path,
) -> dict[str, Any]:
    """Suite that has progress.json but no summary yet — still running."""
    sid = str(progress.get("suite_run_id") or suite_dir.name)
    total = int(progress.get("total") or 0)
    done = int(progress.get("done") or 0)
    did, ver = dataset_identity(progress, location=str(suite_dir / "progress.json"))
    ref = dataset_ref(did, ver)
    return {
        "job_id": sid,
        "job_name": sid,
        "source_kind": "suite",
        "source": did,
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "agent_label": "",
        "model_label": "",
        "reasoning_effort": "",
        "provider_label": "",
        "environment": None,
        "result": None,
        "pass_rate": None,
        "mean_score": None,
        "metrics": {"n_tasks": total, "n_pass": 0, "n_fail": 0, "n_error": 0},
        "started": progress.get("updated_at"),
        "duration": None,
        "n_attempts": progress.get("n_attempts"),
        "trials_done": done,
        "trials_total": total,
        "exit_code": None,
        "task_count": total,
        "summary_path": str(suite_dir / "progress.json"),
        "progress": progress,
        "status": str(progress.get("status") or "running"),
        "note": "suite in progress",
    }


def chart_task_refs(refs: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Trial squares for the suite waffle. No overlay, no error text."""
    out: list[dict[str, object]] = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        task_id = str(ref.get("task_id") or "").strip()
        if not task_id:
            continue
        row: dict[str, object] = {"task_id": task_id}
        for key in ("status", "score", "run_id", "n", "c", "attempt_run_ids"):
            if key in ref:
                row[key] = ref[key]
        previous = ref.get("previous")
        if isinstance(previous, list):
            prev_out: list[dict[str, object]] = []
            for item in previous:
                if not isinstance(item, dict):
                    continue
                prev: dict[str, object] = {
                    key: item[key]
                    for key in ("run_id", "status", "score", "attempt_index")
                    if key in item
                }
                if prev:
                    prev_out.append(prev)
            if prev_out:
                row["previous"] = prev_out
        run_ids = [str(row.get("run_id") or "").strip()]
        extra = row.get("attempt_run_ids")
        if isinstance(extra, list):
            run_ids.extend(str(item or "").strip() for item in extra)
        if any(run_ids):
            row["has_attempt_content"] = True
        out.append(row)
    return out


def merge_live_progress(
    row: dict[str, Any], summary: Mapping[str, Any], *, suite_dir: Path
) -> None:
    """Merge progress.json into a row backed by an in-progress summary snapshot."""
    status = str(summary.get("status") or "").strip().lower() or None
    row["status"] = status
    if status not in {"running", "cancelling"}:
        return
    progress = load_progress(suite_dir)
    if progress is None:
        return
    raw_metrics = row.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    row["progress"] = progress
    planned = int(progress.get("total") or 0)
    if planned:
        row["trials_total"] = planned
        row["task_count"] = planned
    row["trials_done"] = (
        int(metrics.get("n_pass") or 0)
        + int(metrics.get("n_fail") or 0)
        + int(metrics.get("n_error") or 0)
    )


def job_row(
    summary: dict[str, Any],
    *,
    suite_dir: Path,
    dataset_root: Path,
    index: EvidenceIndex | None = None,
) -> dict[str, Any]:
    from ageval.config.overlay_files import overlay_paths_from_job_overlay
    from ageval.config.profiles import display_labels_from_overlay

    metrics, refs = suite_document.metrics_and_refs(summary)
    n_tasks = int(metrics.get("n_tasks") or len(refs) or 0)
    n_done = int(metrics.get("n_pass") or 0) + int(metrics.get("n_fail") or 0)
    trials_done = (
        n_done
        if n_done
        else int(metrics.get("n_pass") or 0)
        + int(metrics.get("n_fail") or 0)
        + int(metrics.get("n_error") or 0)
    )
    if trials_done == 0 and n_tasks:
        trials_done = len(refs) if refs else n_tasks

    overlay = overlay_from_job_summary(summary, dataset_root=dataset_root, index=index)
    agent_label, model_label = display_labels_from_overlay(overlay)
    if not agent_label:
        agent_label = str(summary.get("agent_label") or "")
    if not model_label:
        model_label = str(summary.get("model_label") or "")

    did, ver = dataset_identity(summary, location=str(suite_dir / "summary.json"))
    ref = dataset_ref(did, ver)
    row: dict[str, Any] = {
        "job_id": str(summary.get("suite_run_id") or suite_dir.name),
        "job_name": str(summary.get("suite_run_id") or suite_dir.name),
        "source_kind": "suite",
        "source": did,
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "agent_label": agent_label,
        "model_label": model_label,
        "reasoning_effort": reasoning_effort_from_summary(summary),
        "overlays": overlay_paths_from_job_overlay(overlay),
        "provider_label": str(summary.get("provider_label") or ""),
        "environment": environment_from_overlay(overlay),
        "result": metrics.get("mean_score"),
        "pass_rate": metrics.get("pass_rate"),
        "mean_score": metrics.get("mean_score"),
        "metrics": metrics,
        "task_refs": chart_task_refs(refs),
        "started": summary.get("created_at"),
        "duration": summary.get("duration"),
        "n_attempts": summary.get("n_attempts"),
        "trials_done": trials_done,
        "trials_total": n_tasks or len(refs),
        "exit_code": summary.get("exit_code"),
        "task_count": n_tasks or len(refs),
        "summary_path": str(suite_dir / "summary.json"),
        "note": summary.get("note") or "per-task evaluator verdicts only; no suite-level PASS",
    }
    merge_live_progress(row, summary, suite_dir=suite_dir)
    return row


def slim_suite_metrics(metrics: Mapping[str, object]) -> dict[str, object]:
    """Keep scalar summary metrics for table & Pareto; drop bulky per_task detail."""
    return {key: value for key, value in metrics.items() if key != "per_task"}


def indexed_suite_row(
    row: IndexedSuite,
    *,
    dataset_root: Path,
    index: EvidenceIndex,
    reconcile_fallback: bool = True,
    include_task_refs: bool = False,
    attempt_cache: Mapping[str, IndexedAttempt] | None = None,
) -> dict[str, object]:
    """Assemble a jobs-table suite row directly from an indexed SQLite row."""
    from ageval.config.overlay_files import overlay_paths_from_job_overlay
    from ageval.config.profiles import display_labels_from_overlay

    suite_dir = suite_root(dataset_root) / row.dir_name
    if not row.has_summary:
        progress = row.progress if isinstance(row.progress, dict) else {}
        return in_progress_suite_row(progress, suite_dir=suite_dir)

    did, ver = dataset_identity(
        {"dataset_id": row.dataset_id, "dataset_version": row.dataset_version},
        location=str(suite_dir / "summary.json"),
    )
    ref = dataset_ref(did, ver)
    metrics: dict[str, object] = (
        slim_suite_metrics(row.metrics)
        if isinstance(row.metrics, dict) and row.metrics
        else {
            "pass_rate": 0.0,
            "mean_score": 0.0,
            "n_tasks": 0,
            "n_pass": 0,
            "n_fail": 0,
            "n_error": 0,
            "missing_score_as": 0.0,
        }
    )
    refs = row.task_refs
    raw_n_tasks = metrics.get("n_tasks")
    n_tasks = (
        (
            int(raw_n_tasks)
            if isinstance(raw_n_tasks, int | float) and not isinstance(raw_n_tasks, bool)
            else 0
        )
        or row.n_tasks
        or len(refs)
    )
    raw_pass = metrics.get("n_pass")
    raw_fail = metrics.get("n_fail")
    raw_err = metrics.get("n_error")
    n_pass = (
        int(raw_pass) if isinstance(raw_pass, int | float) and not isinstance(raw_pass, bool) else 0
    )
    n_fail = (
        int(raw_fail) if isinstance(raw_fail, int | float) and not isinstance(raw_fail, bool) else 0
    )
    n_err = (
        int(raw_err) if isinstance(raw_err, int | float) and not isinstance(raw_err, bool) else 0
    )
    n_done = n_pass + n_fail
    trials_done = n_done if n_done else n_pass + n_fail + n_err
    if trials_done == 0 and n_tasks:
        trials_done = len(refs) if refs else n_tasks

    overlay: dict[str, object] | None = (
        dict(row.job_overlay) if isinstance(row.job_overlay, dict) else None
    )
    has_profiles = (
        isinstance(overlay, dict)
        and isinstance(overlay.get("agent_profiles"), dict)
        and bool(overlay.get("agent_profiles"))
    )
    if not environment_from_overlay(overlay) and not has_profiles and row.first_run_id:
        fallback_attempt = (
            attempt_cache.get(row.first_run_id)
            if attempt_cache is not None
            else index.get_attempt(row.first_run_id, reconcile=reconcile_fallback)
        )
        overlay = overlay_from_indexed_attempt(overlay, fallback_attempt)

    agent_label, model_label = display_labels_from_overlay(overlay)
    if not agent_label:
        agent_label = row.agent_label
    if not model_label:
        model_label = row.model_label

    status = (
        row.status.strip().lower() if isinstance(row.status, str) and row.status.strip() else None
    )
    out: dict[str, object] = {
        "job_id": row.suite_run_id or row.dir_name,
        "job_name": row.suite_run_id or row.dir_name,
        "source_kind": "suite",
        "source": did,
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "agent_label": agent_label,
        "model_label": model_label,
        "reasoning_effort": row.reasoning_effort,
        "overlays": overlay_paths_from_job_overlay(overlay) if overlay else list(row.overlays),
        "provider_label": row.provider_label,
        "environment": environment_from_overlay(overlay),
        "result": metrics.get("mean_score"),
        "pass_rate": metrics.get("pass_rate"),
        "mean_score": metrics.get("mean_score"),
        "metrics": metrics,
        "started": row.created_at,
        "duration": row.duration,
        "n_attempts": row.n_attempts,
        "trials_done": trials_done,
        "trials_total": n_tasks or len(refs),
        "exit_code": row.exit_code,
        "task_count": n_tasks or len(refs),
        "summary_path": str(suite_dir / "summary.json"),
        "note": row.note or "per-task evaluator verdicts only; no suite-level PASS",
        "status": status,
    }
    if include_task_refs:
        out["task_refs"] = chart_task_refs(refs)
    if status in {"running", "cancelling"} and isinstance(row.progress, dict):
        out["progress"] = dict(row.progress)
        raw_total = row.progress.get("total")
        planned = (
            int(raw_total)
            if isinstance(raw_total, int | float) and not isinstance(raw_total, bool)
            else 0
        )
        if planned:
            out["trials_total"] = planned
            out["task_count"] = planned
        out["trials_done"] = n_pass + n_fail + n_err
    return out


def indexed_single_job_row(
    row: IndexedAttempt,
    *,
    dataset_root: Path,
) -> dict[str, object]:
    """Assemble a single-attempt jobs row directly from an indexed SQLite row."""
    evidence = (dataset_root / row.rel_path).resolve(strict=False)
    did, ver = dataset_identity(
        {"dataset_id": row.dataset_id, "dataset_version": row.dataset_version},
        location=str(evidence / "lock.json"),
    )
    ref = dataset_ref(did, ver)
    task_id = row.task_id or ""
    status = row.status.upper() if row.status else None
    is_pass = status == "PASS"
    duration = format_duration_ms(row.duration_ms) if row.duration_ms is not None else None
    replay_doc = dict(row.replay) if isinstance(row.replay, dict) else None
    is_replay = bool(replay_doc and replay_doc.get("parent_attempt_id"))
    return {
        "job_id": row.run_id,
        "job_name": row.run_id,
        "source_kind": "single",
        "source": task_id or "single",
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "agent_label": row.agent_label,
        "model_label": row.model_label,
        "fork": dict(row.fork) if isinstance(row.fork, dict) else None,
        "replay": replay_doc,
        "reasoning_effort": row.reasoning_effort,
        "overlays": list(row.overlays),
        "provider_label": row.provider_label,
        "environment": row.environment,
        "result": row.score,
        "pass_rate": None if is_replay else (1.0 if is_pass else 0.0),
        "mean_score": None if is_replay else row.score,
        "metrics": (
            {"n_tasks": 0, "n_pass": 0}
            if is_replay
            else {"n_tasks": 1, "n_pass": 1 if is_pass else 0}
        ),
        "started": row.started_at,
        "duration": duration,
        "n_attempts": 1,
        "trials_done": 1,
        "trials_total": 1,
        "exit_code": row.exit_code,
        "task_count": 1,
        "summary_path": str(evidence / "result.json"),
        "task_id": task_id,
        "status": status,
        "score": row.score,
        "run_id": row.run_id,
        "error": row.error,
        "limit": row.limit_name,
        "note": (
            "diagnostic replay; excluded from fresh benchmark aggregates"
            if is_replay
            else "single-task attempt; per-task evaluator verdicts only"
        ),
    }


def single_job_row(evidence: Path, *, run_id: str) -> dict[str, Any]:
    from ageval.config.overlay_files import overlay_paths_from_job_overlay
    from ageval.config.profiles import reasoning_effort_from_overlay
    from ageval.evidence.attempt_record import read_attempt_result
    from ageval.evidence.fork_cuts import fork_marker
    from ageval.evidence.replay_input import replay_marker

    result = read_attempt_result(evidence) or {}
    lock = read_json_object(evidence / "lock.json") or {}
    summary = read_json_object(evidence / "summary.json") or {}
    task_id = str(result.get("task_id") or lock.get("task_id") or "")
    status = str(result.get("status") or "")
    score = result.get("score")
    timing = phase_timing(summary)
    started = started_at(timing)
    agent_label, model_label = labels_from_lock(lock, result)
    overlay = lock.get("job_overlay") if isinstance(lock.get("job_overlay"), dict) else None
    did, ver = dataset_identity(lock, location=str(evidence / "lock.json"))
    ref = dataset_ref(did, ver)
    replay_doc = replay_marker(result, summary)
    is_replay = bool(replay_doc and replay_doc.get("parent_attempt_id"))
    return {
        "job_id": run_id,
        "job_name": run_id,
        "source_kind": "single",
        "source": task_id or "single",
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "agent_label": agent_label,
        "model_label": model_label,
        "fork": fork_marker(result, summary),
        "replay": replay_doc,
        "reasoning_effort": reasoning_effort_from_overlay(overlay),
        "overlays": overlay_paths_from_job_overlay(overlay) if overlay else [],
        "provider_label": str(lock.get("provider_label") or result.get("provider_label") or ""),
        "environment": environment_kind(lock, result),
        "result": score,
        "pass_rate": None if is_replay else (1.0 if status.upper() == "PASS" else 0.0),
        "mean_score": None if is_replay else score,
        "metrics": (
            {"n_tasks": 0, "n_pass": 0}
            if is_replay
            else {"n_tasks": 1, "n_pass": 1 if status.upper() == "PASS" else 0}
        ),
        "started": started,
        "duration": duration_label(timing),
        "n_attempts": 1,
        "trials_done": 1,
        "trials_total": 1,
        "exit_code": result.get("exit_code"),
        "task_count": 1,
        "summary_path": str(evidence / "result.json"),
        "task_id": task_id,
        "status": status.upper() if status else None,
        "score": score,
        "run_id": run_id,
        "error": result.get("error"),
        "limit": result.get("limit"),
        "note": (
            "diagnostic replay; excluded from fresh benchmark aggregates"
            if is_replay
            else "single-task attempt; per-task evaluator verdicts only"
        ),
    }


def build_suite_job_detail(
    root: Path,
    *,
    suite_dir: Path,
    summary: dict[str, Any],
    progress: dict[str, Any] | None,
    include_previous_stamps: bool,
) -> dict[str, Any]:
    idx = evidence_index(root)
    job = job_row(summary, suite_dir=suite_dir, dataset_root=root, index=idx)
    if progress is not None:
        job["progress"] = progress
    refs = ensure_task_refs(summary)
    by_id: dict[str, dict[str, Any]] = {}
    for t in task_dicts(summary):
        if t.get("task_id"):
            by_id[str(t["task_id"])] = t

    prepared: list[
        tuple[
            Mapping[str, object],
            dict[str, Any],
            str,
            str,
            object,
            object,
            object,
            list[dict[str, object]],
            list[str],
            list[dict[str, object]],
        ]
    ] = []
    needed_run_ids: list[str] = []
    for ref in refs:
        tid = str(ref.get("task_id") or "")
        full = by_id.get(tid, {})
        status = str(full.get("status") or ref.get("status") or "")
        score = full.get("score") if full.get("score") is not None else ref.get("score")
        error = full.get("error") if full else ref.get("error")
        limit = full.get("limit") if full else ref.get("limit")
        attempt_rows = attempts_for_task(summary, tid)
        if not attempt_rows:
            rid = full.get("run_id") or ref.get("run_id")
            if rid:
                attempt_rows = [
                    {
                        "task_id": tid,
                        "run_id": rid,
                        "status": status,
                        "score": score,
                        "error": error,
                        "limit": limit,
                        "exit_code": full.get("exit_code"),
                        "duration": full.get("duration"),
                    }
                ]
        attempt_run_ids = [
            str(a.get("run_id")).strip()
            for a in attempt_rows
            if a.get("run_id") and str(a.get("run_id")).strip()
        ]
        needed_run_ids.extend(attempt_run_ids)
        raw_previous = previous_entries(ref, attempt_rows, dataset_root=None)
        if include_previous_stamps:
            for item in raw_previous:
                if not item.get("started_at"):
                    prev_rid = str(item.get("run_id") or "").strip()
                    if prev_rid:
                        needed_run_ids.append(prev_rid)
        prepared.append(
            (
                ref,
                full,
                tid,
                status,
                score,
                error,
                limit,
                attempt_rows,
                attempt_run_ids,
                raw_previous,
            )
        )

    attempt_cache = idx.get_attempts_by_ids(needed_run_ids) if needed_run_ids else {}

    task_rows: list[dict[str, object]] = []
    for (
        ref,
        full,
        tid,
        status,
        score,
        error,
        limit,
        attempt_rows,
        attempt_run_ids,
        raw_previous,
    ) in prepared:
        n_val = full.get("n") if full.get("n") is not None else ref.get("n")
        if n_val is None:
            n_val = len(attempt_run_ids) or None
        previous = raw_previous
        if include_previous_stamps:
            for item in previous:
                if item.get("started_at"):
                    continue
                prev_rid = str(item.get("run_id") or "").strip()
                if not prev_rid:
                    continue
                started = started_from_run_dir(root, prev_rid, attempt_cache=attempt_cache)
                if started:
                    item["started_at"] = started
        timing = task_timing(
            root, attempt_run_ids, full.get("duration"), attempt_cache=attempt_cache
        )
        task_rows.append(
            {
                "task_id": tid,
                "status": status.upper() if status else None,
                "score": score,
                "run_id": attempt_run_ids[0]
                if attempt_run_ids
                else full.get("run_id") or ref.get("run_id"),
                "attempt_run_ids": attempt_run_ids,
                "previous": previous,
                "attempts": attempt_rows,
                "error": error,
                "limit": limit,
                "exit_code": full.get("exit_code"),
                "agent_label": job.get("agent_label") or "",
                "model_label": job.get("model_label") or "",
                "reasoning_effort": job.get("reasoning_effort") or "",
                "provider_label": job.get("provider_label") or "",
                "dataset": job.get("dataset_ref") or job.get("dataset_id"),
                "duration": timing["duration"],
                "duration_ms": timing["duration_ms"],
                "finished_at": timing["finished_at"],
                "phase_timing": full.get("phase_timing"),
                "n": n_val,
                "c": full.get("c") if full.get("c") is not None else ref.get("c"),
            }
        )

    settled_ids = {str(row.get("task_id") or "") for row in task_rows}
    task_rows.extend(planned_pending_rows(progress, settled_ids))

    return {
        "ok": True,
        "job": job,
        "tasks": task_rows,
        "task_count": len(task_rows),
        "progress": progress,
        "commands": commands_for(root),
        "note": job.get("note"),
    }


def build_in_progress_suite_job(
    root: Path, *, suite_dir: Path, progress: Mapping[str, Any]
) -> dict[str, Any]:
    job = in_progress_suite_row(progress, suite_dir=suite_dir)
    raw_running = progress.get("running")
    running: list[object] = raw_running if isinstance(raw_running, list) else []
    task_rows: list[dict[str, object]] = []
    for item in running:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("task_id") or "")
        if not tid:
            continue
        task_rows.append(
            {
                "task_id": tid,
                "status": str(item.get("phase") or "running").upper(),
                "score": None,
                "run_id": None,
                "attempt_run_ids": [],
                "attempts": [],
                "error": None,
                "limit": None,
                "n": 1,
            }
        )
    present_ids = {str(row.get("task_id") or "") for row in task_rows}
    task_rows.extend(planned_pending_rows(progress, present_ids))
    return {
        "ok": True,
        "job": job,
        "tasks": task_rows,
        "task_count": int(progress.get("total") or len(task_rows) or 0),
        "progress": progress,
        "commands": commands_for(root),
        "note": job.get("note"),
    }


def build_single_job(root: Path, job_id: str) -> dict[str, Any]:
    attempt = evidence_index(root).get_attempt(job_id)
    if attempt is None:
        raise ConfigError(
            "unknown_task",
            f"suite run not found: {job_id}",
            location=job_id,
        )
    job = indexed_single_job_row(attempt, dataset_root=root)
    task_id = str(job.get("task_id") or "")
    task_rows = [
        {
            "task_id": task_id,
            "status": job.get("status"),
            "score": job.get("score"),
            "run_id": job_id,
            "attempt_run_ids": [job_id],
            "attempts": [
                {
                    "task_id": task_id,
                    "run_id": job_id,
                    "status": job.get("status"),
                    "score": job.get("score"),
                    "error": job.get("error"),
                    "limit": job.get("limit"),
                    "exit_code": job.get("exit_code"),
                    "duration": job.get("duration"),
                    "started": job.get("started"),
                }
            ],
            "error": job.get("error"),
            "limit": job.get("limit"),
            "exit_code": job.get("exit_code"),
            "agent_label": job.get("agent_label") or "",
            "model_label": job.get("model_label") or "",
            "reasoning_effort": job.get("reasoning_effort") or "",
            "provider_label": job.get("provider_label") or "",
            "dataset": job.get("dataset_ref") or job.get("dataset_id"),
            "duration": job.get("duration"),
            "n": 1,
        }
    ]
    return {
        "ok": True,
        "job": job,
        "tasks": task_rows,
        "task_count": 1,
        "progress": None,
        "commands": commands_for(root, task_id=task_id or None),
        "note": job.get("note"),
    }


def build_job_task_detail(
    root: Path,
    *,
    job_id: str,
    task_id: str,
    job_payload: Mapping[str, Any],
) -> dict[str, Any]:
    match: dict[str, Any] | None = None
    for row in job_payload["tasks"]:
        if row.get("task_id") == task_id:
            match = row
            break
    if match is None:
        raise ConfigError(
            "unknown_task",
            f"task {task_id!r} not in suite run {job_id!r}",
            location=task_id,
        )

    cmds = commands_for(root, task_id=task_id)
    run_cmd = cmds.get("run_task") or cmds.get("run_suite")

    started = job_payload["job"].get("started")
    attempt_src = match.get("attempts")
    if not isinstance(attempt_src, list) or not attempt_src:
        rid = match.get("run_id")
        attempt_src = (
            [
                {
                    "run_id": rid,
                    "status": match.get("status"),
                    "score": match.get("score"),
                    "error": match.get("error"),
                    "limit": match.get("limit"),
                    "exit_code": match.get("exit_code"),
                    "duration": match.get("duration"),
                }
            ]
            if rid
            else []
        )
    trials_out: list[dict[str, object]] = []
    for row in attempt_src:
        if not isinstance(row, dict):
            continue
        rid = row.get("run_id") or match.get("run_id")
        if not rid:
            continue
        score = row.get("score") if row.get("score") is not None else match.get("score")
        trials_out.append(
            {
                "trial_id": rid,
                "task_id": task_id,
                "status": row.get("status") or match.get("status"),
                "reward": score,
                "score": score,
                "duration": row.get("duration") or match.get("duration"),
                "started": row.get("started") or started,
                "error": row["error"] if "error" in row else match.get("error"),
                "limit": row["limit"] if "limit" in row else match.get("limit"),
                "run_id": rid,
                "exit_code": row.get("exit_code")
                if row.get("exit_code") is not None
                else match.get("exit_code"),
                "attempt_index": row.get("attempt_index"),
            }
        )

    return {
        "ok": True,
        "job": job_payload["job"],
        "task": match,
        "trials": trials_out,
        "agent_label": match.get("agent_label") or job_payload["job"].get("agent_label"),
        "model_label": match.get("model_label") or job_payload["job"].get("model_label"),
        "reasoning_effort": match.get("reasoning_effort")
        or job_payload["job"].get("reasoning_effort"),
        "provider_label": match.get("provider_label") or job_payload["job"].get("provider_label"),
        "dataset": match.get("dataset") or job_payload["job"].get("source"),
        "commands": cmds,
        "run_command": run_cmd,
        "breadcrumb": [
            {"label": "Jobs", "href": "/"},
            {"label": job_id, "href": f"/jobs/{job_id}"},
            {"label": task_id, "href": None},
        ],
        "note": "per-task evaluator verdicts only; no suite-level PASS",
    }
