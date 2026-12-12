"""Suite summary/progress persistence, metrics roll-up, and final settlement.

Owns everything written to ``.ageval/suite-runs/<id>/``:
- ``progress.json`` snapshots
- Live observational ``summary.json`` snapshots during execution
- Final ``summary.json`` roll-up, history ``previous[]`` chains, and exit status
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace as replace_plan
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ageval.application.suite import document
from ageval.application.suite.planner import (
    ExecutionPlan,
    SuitePlan,
    is_cancelled_placeholder,
    suite_dir_for,
)
from ageval.application.suite.suite_config_fingerprint import collect_suite_config
from ageval.application.suite.suite_metrics import (
    aggregate_k_metrics,
    extend_slot_previous,
    metrics_payload_from_k_agg,
    slot_key,
    task_refs_for_summary,
)
from ageval.application.suite.suite_usage import collect_suite_usage

ProgressCallback = Callable[[dict[str, Any]], None]


def write_suite_progress(
    plan: SuitePlan,
    *,
    done: int,
    total: int,
    running: Sequence[Mapping[str, object]],
    status: str = "running",
    skipped: int = 0,
    retried: int = 0,
    cancel_requested: bool = False,
    preempt_requested: bool = False,
) -> None:
    """Job progress snapshot for viewer / status (D2)."""
    suite_dir = suite_dir_for(plan)
    suite_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "ageval.suite.progress/1",
        "suite_run_id": plan.suite_run_id,
        "dataset_id": plan.dataset_id,
        "dataset_version": plan.dataset_version,
        "status": status,
        "done": done,
        "total": total,
        "skipped": skipped,
        "retried": retried,
        "n_attempts": plan.n_attempts,
        "max_concurrent_tasks": plan.max_concurrent_tasks,
        "max_tasks": plan.max_tasks,
        # The full planned axis so the viewer can mark unrun tasks as pending.
        "task_ids": list(plan.task_ids),
        "running": [dict(item) for item in running],
        "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "cancel_requested": cancel_requested,
        "preempt_requested": preempt_requested,
    }
    out = suite_dir / "progress.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(out)
    sync_suite_index(plan.dataset_root, suite_dir)


def _attempt_for_run_id(rollup: Mapping[str, object]) -> Mapping[str, object]:
    """The attempt ``run_id`` points at, otherwise the first sample."""
    nested = rollup.get("attempts")
    rows = [row for row in nested if isinstance(row, Mapping)] if isinstance(nested, list) else []
    run_id = str(rollup.get("run_id") or "")
    if run_id:
        for row in rows:
            if str(row.get("run_id") or "") == run_id:
                return row
    return rows[0] if rows else {}


def task_row_from_rollup(t: Mapping[str, object]) -> dict[str, Any]:
    """One stable ``tasks[]`` row for any k (roll-up + primary attempt surface)."""
    nested = t.get("attempts")
    first: Mapping[str, object] = (
        nested[0] if isinstance(nested, list) and nested and isinstance(nested[0], Mapping) else {}
    )
    pointed = _attempt_for_run_id(t)
    raw_first_metrics = first.get("metrics")
    first_metrics = dict(raw_first_metrics) if isinstance(raw_first_metrics, dict) else {}
    return {
        "task_id": t.get("task_id"),
        "status": t.get("status"),
        "score": t.get("score"),
        "limit": pointed.get("limit"),
        "n": t.get("n"),
        "c": t.get("c"),
        "run_id": t.get("run_id"),
        "pass_at_k": t.get("pass_at_k") or {},
        "pass_power_k": t.get("pass_power_k") or {},
        "attempt_indices": t.get("attempt_indices"),
        # Primary attempt surface (k==1 ≡ the only sample; k>1 = first by index).
        "exit_code": first.get("exit_code"),
        "metrics": first_metrics,
        "digest": first.get("digest"),
        "error": pointed.get("error"),
        "attempt_index": first.get("attempt_index", 0),
        "phase_timing": first.get("phase_timing"),
        "duration": first.get("duration"),
    }


def counts_and_exit_code(tasks_out: Sequence[Mapping[str, object]]) -> tuple[dict[str, int], int]:
    counts = {"pass": 0, "fail": 0, "error": 0, "skipped": 0}
    suspended = 0
    for row in tasks_out:
        st = str(row.get("status") or "").upper()
        if st == "PASS":
            counts["pass"] += 1
        elif st == "FAIL":
            counts["fail"] += 1
        elif st == "SUSPENDED":
            suspended += 1
        else:
            counts["error"] += 1

    if suspended:
        counts["suspended"] = suspended
    if counts["error"] > 0 or suspended:
        exit_code = 2
    elif counts["fail"] > 0:
        exit_code = 1
    else:
        exit_code = 0
    return counts, exit_code


def metrics_from_k_agg(k_agg: Mapping[str, Any], *, n_attempts: int) -> dict[str, Any]:
    metrics = metrics_payload_from_k_agg(k_agg)
    metrics["n_attempts"] = n_attempts
    return metrics


def build_summary(
    plan: SuitePlan,
    attempts: Sequence[Mapping[str, object]],
    *,
    overrides: dict[str, Any] | None,
    profiles_path: Path | str | None,
    created_at: str | None = None,
    inflight_peak: int = 0,
) -> dict[str, Any]:
    """Roll attempts → tasks + metrics; write identity fields (no k in fingerprint)."""
    k_agg = aggregate_k_metrics(
        attempts,
        task_ids=plan.task_ids,
        n_attempts=plan.n_attempts,
    )
    task_rows = list(k_agg.pop("task_rows"))
    # Single shape for k==1 and k>1. Full samples live under ``attempts[]``.
    tasks_out = [task_row_from_rollup(t) for t in task_rows]
    metrics = metrics_from_k_agg(k_agg, n_attempts=plan.n_attempts)
    counts, exit_code = counts_and_exit_code(tasks_out)

    # Fingerprint from one row per task (prefer a PASS attempt's run_id).
    fp_rows: list[dict[str, object]] = []
    by_task_attempt: dict[str, list[Mapping[str, object]]] = {}
    for a in attempts:
        tid = str(a.get("task_id") or "")
        by_task_attempt.setdefault(tid, []).append(a)
    for tid in plan.task_ids:
        rows = by_task_attempt.get(tid, [])
        pick = None
        for r in rows:
            if str(r.get("status") or "").upper() == "PASS" and r.get("run_id"):
                pick = r
                break
        if pick is None and rows:
            pick = rows[0]
        if pick is not None:
            fp_rows.append({"task_id": tid, "run_id": pick.get("run_id")})
        else:
            fp_rows.append({"task_id": tid, "run_id": None})

    config_fields = collect_suite_config(
        plan.dataset_root,
        fp_rows,
        overrides=overrides,
        task_ids=plan.task_ids,
        profiles_path=profiles_path,
        layout=plan.layout,
    )
    usage_probe = {
        "attempts": attempts,
        "task_refs": task_refs_for_summary(tasks_out, attempts=attempts),
        "job_overlay": config_fields.get("job_overlay"),
        "model_label": config_fields.get("model_label") or "",
    }
    usage = collect_suite_usage(plan.dataset_root, usage_probe)
    if usage:
        metrics["usage"] = usage

    summary: dict[str, Any] = {
        "schema": "ageval.suite.summary/1",
        "suite_run_id": plan.suite_run_id,
        "dataset_id": plan.dataset_id,
        "dataset_version": plan.dataset_version,
        "max_concurrent_tasks": plan.max_concurrent_tasks,
        "max_tasks": plan.max_tasks,
        "n_attempts": plan.n_attempts,
        "task_ids": list(plan.task_ids),
        "attempts": list(attempts),
        "tasks": tasks_out,
        "task_refs": task_refs_for_summary(tasks_out, attempts=attempts),
        "counts": counts,
        # Observational aggregates (leaderboard / job stats); never suite PASS.
        "metrics": metrics,
        "exit_code": exit_code,
        "created_at": created_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "inflight_peak": inflight_peak,
        "config_fingerprint": config_fields["config_fingerprint"],
        "config_homogeneous": config_fields["config_homogeneous"],
        "actors_summary": config_fields["actors_summary"],
        "agent_label": config_fields.get("agent_label") or "",
        "model_label": config_fields.get("model_label") or "",
        "note": "per-task evaluator verdicts only; no suite-level PASS",
    }
    if config_fields.get("job_overlay") is not None:
        summary["job_overlay"] = config_fields["job_overlay"]
    plugins = config_fields.get("plugins")
    if isinstance(plugins, list) and plugins:
        summary["plugins"] = plugins
    if any(isinstance(a.get("previous"), list) and a["previous"] for a in attempts):
        summary["amended"] = True
    return summary


def _settled_task_ids(plan: SuitePlan, attempts: Sequence[Mapping[str, object]]) -> list[str]:
    """Ids with at least one settled attempt: plan order first, then discovered.

    Mirrors the final summary's task-id union: resume-filter siblings that
    already settled stay listed.
    """
    settled = {str(a.get("task_id") or "") for a in attempts}
    present: list[str] = []
    seen: set[str] = set()

    def _add(tid: str) -> None:
        if tid and tid not in seen:
            seen.add(tid)
            present.append(tid)

    for tid in plan.task_ids:
        _add(tid)
    for tid in settled:
        _add(tid)
    return [tid for tid in present if tid in settled]


def live_summary(
    plan: SuitePlan,
    attempts: Sequence[Mapping[str, object]],
    *,
    created_at: str,
    status: str,
    inflight_peak: int = 0,
) -> dict[str, Any]:
    """In-progress observational snapshot over *settled* attempts only.

    ``metrics.pass_rate`` counts only settled tasks; unrun planned ids appear
    nowhere. No config fingerprint: the final document is the fingerprint
    authority. ``status`` is ``running`` / ``cancelling`` — never a verdict.
    """
    settled_ids = _settled_task_ids(plan, attempts)
    k_agg = aggregate_k_metrics(
        attempts,
        task_ids=settled_ids,
        n_attempts=plan.n_attempts,
    )
    task_rows = list(k_agg.pop("task_rows"))
    tasks_out = [task_row_from_rollup(t) for t in task_rows]
    metrics = metrics_from_k_agg(k_agg, n_attempts=plan.n_attempts)
    counts, exit_code = counts_and_exit_code(tasks_out)
    return {
        "schema": "ageval.suite.summary/1",
        "suite_run_id": plan.suite_run_id,
        "dataset_id": plan.dataset_id,
        "dataset_version": plan.dataset_version,
        "max_concurrent_tasks": plan.max_concurrent_tasks,
        "max_tasks": plan.max_tasks,
        "n_attempts": plan.n_attempts,
        "task_ids": settled_ids,
        "attempts": list(attempts),
        "tasks": tasks_out,
        "task_refs": task_refs_for_summary(tasks_out, attempts=attempts),
        "counts": counts,
        # Observational aggregates; a running snapshot is not suite PASS.
        "metrics": metrics,
        "exit_code": exit_code,
        "status": status,
        "created_at": created_at,
        "inflight_peak": inflight_peak,
        "note": "suite in progress; observational snapshot of settled tasks",
    }


def write_summary(plan: SuitePlan, summary: dict[str, Any]) -> dict[str, Any]:
    suite_dir = document.suite_dir(plan.dataset_root, plan.suite_run_id)
    suite_dir.mkdir(parents=True, exist_ok=True)
    out = suite_dir / "summary.json"
    tmp = out.with_suffix(".tmp")
    # summary_path is host-local; keep off the durable document.
    disk = {k: v for k, v in summary.items() if k != "summary_path"}
    tmp.write_text(json.dumps(disk, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(out)
    sync_suite_index(plan.dataset_root, suite_dir)
    summary["summary_path"] = str(out)
    return summary


def sync_suite_index(dataset_root: Path, suite_dir: Path) -> None:
    """Best-effort upsert of *suite_dir* into the derived SQLite index."""
    from ageval.evidence.index import upsert_suite_for_dir

    def _project(
        doc: Mapping[str, object],
    ) -> tuple[Mapping[str, object], list[dict[str, object]]]:
        metrics, refs = document.metrics_and_refs(dict(doc))
        return metrics, [dict(ref) for ref in refs]

    upsert_suite_for_dir(dataset_root, suite_dir, metrics_projector=_project)


def write_live_snapshot(
    exec_plan: ExecutionPlan,
    new_results: Sequence[Mapping[str, object]],
    *,
    created_at_cell: list[str],
    status: str,
    inflight_peak: int,
) -> None:
    """Rewrite summary.json from settled attempts (live observational view)."""
    settled: list[Mapping[str, object]] = [
        a for a in exec_plan.existing if not is_cancelled_placeholder(a)
    ] + list(new_results)
    if not created_at_cell:
        created_at_cell.append(datetime.now(UTC).isoformat().replace("+00:00", "Z"))
    write_summary(
        exec_plan.plan,
        live_summary(
            exec_plan.plan,
            settled,
            created_at=created_at_cell[0],
            status=status,
            inflight_peak=inflight_peak,
        ),
    )


def _attach_slot_history(
    exec_plan: ExecutionPlan,
    new_results: list[dict[str, object]],
) -> None:
    history_slots = set(exec_plan.replace_keys) | exec_plan.retried_keys
    if history_slots and new_results:
        replaced_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        outgoing = {
            slot_key(row): row for row in exec_plan.existing if slot_key(row) in history_slots
        }
        for row in new_results:
            old_row = outgoing.get(slot_key(row))
            if old_row is None:
                continue
            row["previous"] = extend_slot_previous(old_row, replaced_at=replaced_at)
    if exec_plan.attach_keys and new_results:
        attached = {
            slot_key(row): row
            for row in exec_plan.existing
            if slot_key(row) in exec_plan.attach_keys
        }
        for row in new_results:
            old_row = attached.get(slot_key(row))
            if old_row is None:
                continue
            previous = old_row.get("previous")
            if isinstance(previous, list) and previous:
                row["previous"] = [dict(item) for item in previous if isinstance(item, Mapping)]


def _merge_attempts(
    exec_plan: ExecutionPlan,
    new_results: list[dict[str, object]],
    *,
    resume: bool,
) -> list[dict[str, object]]:
    """Keep real finished rows; drop cancel placeholders / stale rows for re-run slots."""
    new_keys: set[tuple[str, int]] = set()
    for row in new_results:
        tid = str(row.get("task_id") or "")
        idx = row.get("attempt_index")
        if not tid:
            continue
        if not isinstance(idx, int) or isinstance(idx, bool):
            idx = 0
        new_keys.add((tid, idx))

    def _keep_existing(row: Mapping[str, object]) -> bool:
        tid = str(row.get("task_id") or "")
        idx = row.get("attempt_index")
        if not isinstance(idx, int) or isinstance(idx, bool):
            idx = 0
        return (tid, idx) not in new_keys

    existing_rows: list[dict[str, object]] = [dict(a) for a in exec_plan.existing]
    if resume and exec_plan.plan.task_ids:
        planned_set = set(exec_plan.plan.task_ids)
        kept_other = [a for a in existing_rows if str(a.get("task_id") or "") not in planned_set]
        planned_existing = [
            a
            for a in existing_rows
            if str(a.get("task_id") or "") in planned_set and _keep_existing(a)
        ]
        return kept_other + planned_existing + new_results
    if new_keys:
        return [a for a in existing_rows if _keep_existing(a)] + new_results
    return existing_rows + new_results


def _summary_plan_for_settlement(
    exec_plan: ExecutionPlan,
    attempts: Sequence[Mapping[str, object]],
    *,
    resume: bool,
) -> SuitePlan:
    plan = exec_plan.plan
    if not (resume or plan.max_tasks is not None):
        return plan
    all_ids: list[str] = []
    seen: set[str] = set()
    recorded_ids = {str(a.get("task_id") or "") for a in attempts}
    for tid in exec_plan.candidate_ids:
        if plan.max_tasks is not None and tid not in recorded_ids:
            continue
        if tid not in seen:
            all_ids.append(tid)
            seen.add(tid)
    for a in attempts:
        tid = str(a.get("task_id") or "")
        if tid and tid not in seen:
            all_ids.append(tid)
            seen.add(tid)
    summary_plan = replace_plan(plan, task_ids=all_ids)
    max_n = plan.n_attempts
    by_task: dict[str, int] = {}
    for a in attempts:
        tid = str(a.get("task_id") or "")
        by_task[tid] = by_task.get(tid, 0) + 1
    if by_task:
        max_n = max(max_n, max(by_task.values()))
    summary_plan.n_attempts = max_n
    return summary_plan


def settle_suite_run(
    exec_plan: ExecutionPlan,
    *,
    new_results: list[dict[str, object]],
    skipped_cancelled: list[dict[str, object]],
    completed_count: int,
    cancelled: bool,
    preempting: bool,
    cancel_requested: bool,
    preempt_requested: bool,
    inflight_peak: int,
    created_at: str | None,
    resume: bool,
    retry_errors: bool,
    overrides: dict[str, Any] | None,
    profiles_path: Path | str | None,
    emit: ProgressCallback,
) -> dict[str, Any]:
    """Merge attempts, recompute metrics, write final progress & summary.json."""
    plan = exec_plan.plan
    _attach_slot_history(exec_plan, new_results)
    attempts = _merge_attempts(exec_plan, new_results, resume=resume)
    summary_plan = _summary_plan_for_settlement(exec_plan, attempts, resume=resume)

    summary = build_summary(
        summary_plan,
        attempts,
        overrides=overrides,
        profiles_path=profiles_path,
        created_at=created_at,
        inflight_peak=inflight_peak,
    )
    if resume:
        summary["resumed"] = True
        summary["new_attempts"] = len([r for r in new_results if r.get("phase") != "cancelled"])
        summary["skipped_attempts"] = len(exec_plan.done_keys & set(exec_plan.units))
        if retry_errors:
            summary["retried_attempts"] = len(
                [
                    row
                    for row in new_results
                    if row.get("phase") != "cancelled" and slot_key(row) in exec_plan.retried_keys
                ]
            )

    preempted_rows = [row for row in new_results if row.get("phase") == "preempted"]
    if preempting or preempt_requested:
        summary["preempted"] = True
        summary["status"] = "suspended"
        summary["suspended_attempts"] = len(preempted_rows)
        if summary.get("exit_code") == 0 and (skipped_cancelled or preempted_rows):
            summary["exit_code"] = 2
        write_suite_progress(
            plan,
            done=completed_count,
            total=exec_plan.total_units,
            running=[],
            status="suspended",
            skipped=exec_plan.skipped_count,
            retried=exec_plan.retried_count,
            cancel_requested=cancel_requested,
            preempt_requested=preempt_requested,
        )
        emit(
            {
                "type": "suite_preempted",
                "suite_run_id": plan.suite_run_id,
                "done": completed_count,
                "total": exec_plan.total_units,
                "suspended_units": len(preempted_rows),
                "cancelled_units": len(skipped_cancelled),
            }
        )
    elif cancelled or cancel_requested:
        summary["cancelled"] = True
        summary["status"] = "cancelled"
        # Prefer non-zero exit when cancelled with incomplete work.
        if summary.get("exit_code") == 0 and skipped_cancelled:
            summary["exit_code"] = 2
        write_suite_progress(
            plan,
            done=completed_count,
            total=exec_plan.total_units,
            running=[],
            status="cancelled",
            skipped=exec_plan.skipped_count,
            retried=exec_plan.retried_count,
            cancel_requested=cancel_requested,
            preempt_requested=preempt_requested,
        )
        emit(
            {
                "type": "suite_cancelled",
                "suite_run_id": plan.suite_run_id,
                "done": completed_count,
                "total": exec_plan.total_units,
                "cancelled_units": len(skipped_cancelled),
            }
        )
    else:
        summary["status"] = "complete"
        write_suite_progress(
            plan,
            done=completed_count,
            total=exec_plan.total_units,
            running=[],
            status="complete",
            skipped=exec_plan.skipped_count,
            retried=exec_plan.retried_count,
            cancel_requested=cancel_requested,
            preempt_requested=preempt_requested,
        )
        emit(
            {
                "type": "suite_complete",
                "suite_run_id": plan.suite_run_id,
                "done": completed_count,
                "total": exec_plan.total_units,
                "exit_code": summary.get("exit_code"),
            }
        )
    return write_summary(plan, summary)
