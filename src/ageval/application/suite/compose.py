"""Compose a suite-run document from already-sealed local Attempts.

Per-task and sharded invocations (``ageval run --task``) leave Attempts without a
suite parent, so a logically single evaluation cannot be uploaded or read as one
job. This builds the suite document from existing evidence: no Agent is invoked,
no Attempt document is edited, and nothing is re-scored.

Selection is explicit (``run_ids``) or filtered (``task_ids`` / ``statuses``).
Slots are assigned per task in selection order, so a caller that shards by seed
keeps a stable ``attempt_index`` mapping. Config homogeneity is enforced per task:
two Attempts of the same task with different lock digests are different cells and
must not share a suite.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.evidence.locators import default_runs_root, resolve_attempt_run_dir

from .planner import SuitePlan
from .settlement import build_summary, sync_suite_index, write_summary

_EXIT_BY_STATUS = {"PASS": 0, "FAIL": 1}


def _read_json_object(path: Path, *, code: str) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(code, f"missing required document: {path}", location=str(path))
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(code, f"cannot read {path}: {exc}", location=str(path)) from exc
    if not isinstance(doc, dict):
        raise ConfigError(code, f"{path} must be a JSON object", location=str(path))
    return doc


def _attempt_row(
    run_dir: Path,
    run_id: str,
    *,
    task_id: str,
    attempt_index: int,
    lock: dict[str, Any],
) -> dict[str, Any]:
    """Rebuild the runner's attempt row shape from sealed evidence."""
    result = _read_json_object(run_dir / "result.json", code="compose_attempt_invalid")
    status = str(result.get("status") or "ERROR").upper()
    summary_path = run_dir / "summary.json"
    summary: dict[str, Any] = {}
    if summary_path.is_file():
        try:
            loaded = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                summary = loaded
        except (OSError, json.JSONDecodeError):
            summary = {}
    metrics = result.get("metrics")
    error = result.get("error")
    row: dict[str, Any] = {
        "task_id": task_id,
        "attempt_index": attempt_index,
        "exit_code": _EXIT_BY_STATUS.get(status, 2),
        "status": status,
        "score": result.get("score"),
        "limit": result.get("limit"),
        "metrics": dict(metrics) if isinstance(metrics, dict) else {},
        "run_id": run_id,
        "error": error if isinstance(error, dict) else None,
        "phase": "terminal",
        "fork": bool(result.get("fork") or summary.get("fork")),
        "replay": bool(result.get("replay") or summary.get("replay")),
        "digest": lock.get("digest"),
    }
    for key in ("phase_timing", "duration"):
        if summary.get(key) is not None:
            row[key] = summary[key]
    return row


def compose_suite_from_attempts(
    dataset_root: Path | str,
    *,
    run_ids: Sequence[str] | None = None,
    task_ids: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    suite_run_id: str | None = None,
    n_attempts: int | None = None,
    profiles_path: Path | str | None = None,
    overrides: dict[str, Any] | None = None,
    dry_run: bool = False,
    derived_name: str | None = None,
    source_summaries: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """Build ``.ageval/suite-runs/<id>/`` from existing Attempts under *dataset_root*.

    Returns the summary plus selection provenance. With ``dry_run`` nothing is
    written. Fails closed on missing evidence, dataset mismatch, duplicate slots,
    or per-task config heterogeneity.

    ``derived_name`` + ``source_summaries`` mark the document as a shard merge
    (``amended`` / ``derived``) and record ``merge-manifest.json`` plus
    ``sources/<id>.json`` copies, so a merged row keeps its provenance.
    """
    root = Path(dataset_root).expanduser().resolve()
    manifest = load_dataset_manifest(root)
    runs_root = default_runs_root(root)
    if not runs_root.is_dir():
        raise ConfigError(
            "compose_no_attempts",
            f"no Attempt evidence under {runs_root}",
            location=str(root),
        )

    if run_ids:
        candidates = [resolve_attempt_run_dir(root, rid) for rid in run_ids]
    else:
        candidates = sorted(p for p in runs_root.iterdir() if p.is_dir())
    if not candidates:
        raise ConfigError(
            "compose_no_attempts", "selection matched no Attempts", location=str(root)
        )

    task_filter = {str(t) for t in task_ids} if task_ids else None
    status_filter = {str(s).upper() for s in statuses} if statuses else None

    selected: list[tuple[Path, str, dict[str, Any], dict[str, Any]]] = []
    skipped: list[dict[str, str]] = []
    for run_dir in candidates:
        lock_path = run_dir / "lock.json"
        if not lock_path.is_file() or not (run_dir / "result.json").is_file():
            if run_ids:
                raise ConfigError(
                    "compose_attempt_invalid",
                    f"Attempt {run_dir.name} lacks lock.json/result.json",
                    location=str(run_dir),
                )
            skipped.append({"run_id": run_dir.name, "reason": "missing lock/result"})
            continue
        lock = _read_json_object(lock_path, code="compose_attempt_invalid")
        result = _read_json_object(run_dir / "result.json", code="compose_attempt_invalid")
        tid = str(lock.get("task_id") or "")
        if not tid:
            raise ConfigError(
                "compose_attempt_invalid",
                f"Attempt {run_dir.name} lock has no task_id",
                location=str(lock_path),
            )
        if lock.get("dataset_id") != manifest.dataset_id or str(lock.get("dataset_version")) != str(
            manifest.version
        ):
            raise ConfigError(
                "compose_dataset_mismatch",
                f"Attempt {run_dir.name} locked "
                f"{lock.get('dataset_id')}@{lock.get('dataset_version')}, "
                f"dataset root is {manifest.dataset_id}@{manifest.version}",
                location=str(lock_path),
            )
        status = str(result.get("status") or "ERROR").upper()
        if task_filter is not None and tid not in task_filter:
            skipped.append({"run_id": run_dir.name, "reason": "task filter"})
            continue
        if status_filter is not None and status not in status_filter:
            skipped.append({"run_id": run_dir.name, "reason": "status filter"})
            continue
        selected.append((run_dir, run_dir.name, lock, result))

    if not selected:
        raise ConfigError(
            "compose_no_attempts", "selection matched no usable Attempts", location=str(root)
        )

    # Per-task config homogeneity: same task, different digest = different cell.
    digests: dict[str, set[str]] = defaultdict(set)
    for _run_dir, _rid, lock, _ in selected:
        digests[str(lock.get("task_id"))].add(str(lock.get("digest") or ""))
    mixed = {t: sorted(d) for t, d in digests.items() if len(d) > 1}
    if mixed:
        raise ConfigError(
            "compose_config_heterogeneous",
            f"same task carries multiple lock digests (different cells): {mixed}",
            location=str(root),
        )

    per_task: dict[str, list[tuple[Path, str, dict[str, Any]]]] = defaultdict(list)
    for run_dir, rid, lock, _ in selected:
        per_task[str(lock.get("task_id"))].append((run_dir, rid, lock))

    ordered_tasks = sorted(per_task)
    k = n_attempts if n_attempts is not None else max(len(v) for v in per_task.values())
    if k < 1:
        raise ConfigError("invalid_override", "n_attempts must be ≥ 1", location="--n-attempts")
    over = {t: len(v) for t, v in per_task.items() if len(v) > k}
    if over:
        raise ConfigError(
            "invalid_override",
            f"more Attempts than --n-attempts={k} for tasks {over}",
            location="--n-attempts",
        )

    attempts: list[dict[str, Any]] = []
    for tid in ordered_tasks:
        for idx, (run_dir, rid, lock) in enumerate(per_task[tid]):
            attempts.append(_attempt_row(run_dir, rid, task_id=tid, attempt_index=idx, lock=lock))

    plan_kwargs: dict[str, Any] = {
        "dataset_id": manifest.dataset_id,
        "dataset_version": manifest.version,
        "dataset_root": root,
        "task_ids": ordered_tasks,
        "max_concurrent_tasks": 1,
        "n_attempts": k,
        "layout": "ageval",
    }
    if suite_run_id:
        plan_kwargs["suite_run_id"] = suite_run_id
    plan = SuitePlan(**plan_kwargs)
    summary = build_summary(plan, attempts, overrides=overrides, profiles_path=profiles_path)
    summary["status"] = "complete"
    summary["note"] = (
        str(summary.get("note") or "")
        + "; composed from existing local Attempts (no Agent re-run, no re-score)"
    ).lstrip("; ")

    provenance = {
        "schema": "ageval.suite.compose/1",
        "suite_run_id": plan.suite_run_id,
        "dataset_id": manifest.dataset_id,
        "dataset_version": manifest.version,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "selection": {
            "run_ids": list(run_ids) if run_ids else None,
            "task_ids": sorted(task_filter) if task_filter else None,
            "statuses": sorted(status_filter) if status_filter else None,
        },
        "n_attempts": k,
        "attempt_run_ids": [a["run_id"] for a in attempts],
        "skipped": skipped,
        "dry_run": bool(dry_run),
    }

    if not dry_run:
        write_summary(plan, summary)
        suite_dir = Path(summary["summary_path"]).parent
        if derived_name:
            import hashlib

            sources = []
            src_dir = suite_dir / "sources"
            src_dir.mkdir(exist_ok=True)
            for sp in source_summaries or []:
                sp = Path(sp)
                if not sp.is_file():
                    raise ConfigError(
                        "compose_source_missing",
                        f"source summary not found: {sp}",
                        location=str(sp),
                    )
                sid = sp.parent.name
                sources.append(
                    {
                        "suite": sid,
                        "summary_sha256": hashlib.sha256(sp.read_bytes()).hexdigest(),
                    }
                )
                (src_dir / f"{sid}.json").write_bytes(sp.read_bytes())
            summary["amended"] = True
            summary["derived"] = {
                "kind": "shard-merge",
                "name": derived_name,
                "merge_manifest": "merge-manifest.json",
                "sources": [s["suite"] for s in sources],
            }
            write_summary(plan, summary)
            (suite_dir / "merge-manifest.json").write_text(
                json.dumps(
                    {
                        "schema": "ageval.derived-merge/1",
                        "derived_suite": plan.suite_run_id,
                        "created_at": provenance["created_at"],
                        "sources": sources,
                        "task_count": len(ordered_tasks),
                        "attempt_immutable": True,
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        (suite_dir / "compose-provenance.json").write_text(
            json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        total = len(ordered_tasks) * k
        (suite_dir / "progress.json").write_text(
            json.dumps(
                {
                    "schema": "ageval.suite.progress/1",
                    "suite_run_id": plan.suite_run_id,
                    "dataset_id": manifest.dataset_id,
                    "dataset_version": manifest.version,
                    "status": "complete",
                    "task_ids": ordered_tasks,
                    "n_attempts": k,
                    "max_concurrent_tasks": 1,
                    "max_tasks": None,
                    "total": total,
                    "done": len(attempts),
                    "running": [],
                    "skipped": 0,
                    "retried": 0,
                    "cancel_requested": False,
                    "preempt_requested": False,
                    "updated_at": provenance["created_at"],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        sync_suite_index(plan.dataset_root, suite_dir)

    return {
        "suite_run_id": plan.suite_run_id,
        "summary_path": summary.get("summary_path"),
        "status": "complete",
        "dry_run": bool(dry_run),
        "dataset_id": manifest.dataset_id,
        "dataset_version": manifest.version,
        "task_ids": ordered_tasks,
        "n_attempts": k,
        "n_attempts_selected": len(attempts),
        "counts": summary.get("counts"),
        "metrics": summary.get("metrics"),
        "config_fingerprint": summary.get("config_fingerprint"),
        "config_homogeneous": summary.get("config_homogeneous"),
        "skipped": skipped,
        "provenance": provenance,
    }
