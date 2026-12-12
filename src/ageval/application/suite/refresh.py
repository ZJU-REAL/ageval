"""Refresh suite slots that point at a re-sealed Attempt.

An explicit ``--resume`` keeps the attempt_id and writes a fresh ``result.json``.
Any saved suite summary whose slot names that run_id must reflect the new
settlement: rebuild the row from evidence and recompute the roll-up. Config
identity fields (fingerprint, actors, labels) stay as the suite recorded them;
a lock-change continuation is disclosed on the Attempt result, not here.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ageval.application.suite.compose import _attempt_row
from ageval.application.suite.settlement import (
    counts_and_exit_code,
    metrics_from_k_agg,
    sync_suite_index,
    task_row_from_rollup,
)
from ageval.application.suite.suite_metrics import aggregate_k_metrics, task_refs_for_summary
from ageval.application.suite.suite_usage import collect_suite_usage
from ageval.evidence.locators import default_runs_root, default_suite_runs_root


def refresh_suite_slots(dataset_root: Path, attempt_id: str) -> list[str]:
    """Re-seal every settled suite slot naming *attempt_id*. Returns suite ids."""
    run_dir = default_runs_root(dataset_root) / attempt_id
    if not (run_dir / "result.json").is_file():
        return []
    lock = _read_json(run_dir / "lock.json") or {}
    suites_root = default_suite_runs_root(dataset_root)
    if not suites_root.is_dir():
        return []
    refreshed: list[str] = []
    for suite_dir in sorted(suites_root.iterdir()):
        summary_path = suite_dir / "summary.json"
        summary = _read_json(summary_path)
        if summary is None:
            continue
        # A live snapshot is observational and owned by the runner; leave it.
        if str(summary.get("status") or "").strip().lower() in {"running", "cancelling"}:
            continue
        attempts = summary.get("attempts")
        if not isinstance(attempts, list):
            continue
        if not any(
            isinstance(a, Mapping) and str(a.get("run_id") or "") == attempt_id for a in attempts
        ):
            continue
        rebuilt = [
            _refreshed_row(run_dir, attempt_id, a, lock)
            if isinstance(a, Mapping) and str(a.get("run_id") or "") == attempt_id
            else dict(a)
            for a in attempts
            if isinstance(a, Mapping)
        ]
        _recompute(dataset_root, summary, rebuilt)
        _write_json(summary_path, summary)
        sync_suite_index(dataset_root, suite_dir)
        refreshed.append(suite_dir.name)
    return refreshed


def _refreshed_row(
    run_dir: Path, attempt_id: str, old: Mapping[str, Any], lock: Mapping[str, Any]
) -> dict[str, Any]:
    row = _attempt_row(
        run_dir,
        attempt_id,
        task_id=str(old.get("task_id") or ""),
        attempt_index=int(old.get("attempt_index") or 0),
        lock=dict(lock),
    )
    # Preserve superseded-chain and fork/replay provenance the runner recorded.
    for key in ("fork", "replay", "previous"):
        if key in old:
            row[key] = old[key]
    return row


def _recompute(dataset_root: Path, summary: dict[str, Any], attempts: list[dict[str, Any]]) -> None:
    task_ids = [str(t) for t in summary.get("task_ids") or []]
    n_attempts = int(summary.get("n_attempts") or 1)
    k_agg = aggregate_k_metrics(attempts, task_ids=task_ids, n_attempts=n_attempts)
    task_rows = list(k_agg.pop("task_rows"))
    tasks_out = [task_row_from_rollup(t) for t in task_rows]
    metrics = metrics_from_k_agg(k_agg, n_attempts=n_attempts)
    counts, exit_code = counts_and_exit_code(tasks_out)
    refs = task_refs_for_summary(tasks_out, attempts=attempts)
    usage = collect_suite_usage(
        dataset_root,
        {
            "attempts": attempts,
            "task_refs": refs,
            "job_overlay": summary.get("job_overlay"),
            "model_label": summary.get("model_label") or "",
        },
    )
    if usage:
        metrics["usage"] = usage
    summary["attempts"] = attempts
    summary["tasks"] = tasks_out
    summary["task_refs"] = refs
    summary["counts"] = counts
    summary["metrics"] = metrics
    summary["exit_code"] = exit_code
    if any(isinstance(a.get("previous"), list) and a["previous"] for a in attempts):
        summary["amended"] = True


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, doc: Mapping[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)
