"""Suite task planning, budget slicing, probe resolution, and resume slot selection.

Owns everything before workers start claiming slots:
- ``plan_suite_run`` / ``task_for_probe`` / ``validate_task_budget``
- ``SuitePlan`` / ``ExecutionPlan``
- Suite locator & run-id extraction
- Resume / ``--replace-slot`` / ``--retry-errors`` / ``--max-tasks`` selection
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as replace_plan
from pathlib import Path
from typing import Any

from ageval.application.suite import document
from ageval.application.suite.suite_config_fingerprint import collect_suite_config
from ageval.application.suite.suite_metrics import (
    flatten_legacy_tasks_as_attempts,
    slot_key,
)
from ageval.config.dataset import list_tasks, load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.model.errors import is_recoverable_agent_invoke_error
from ageval.registry.resolve import resolve_dataset_root


@dataclass
class SuitePlan:
    dataset_id: str
    dataset_version: str
    dataset_root: Path
    task_ids: list[str]
    max_concurrent_tasks: int
    n_attempts: int = 1
    # System id: 8 hex (local job locator only; not package identity). No suite_ prefix.
    suite_run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    layout: str = "ageval"
    max_tasks: int | None = None


@dataclass
class ExecutionPlan:
    """Prepared scheduling slice produced by ``prepare_execution_plan``."""

    plan: SuitePlan
    candidate_ids: list[str]
    existing: list[dict[str, Any]]
    old_summary: dict[str, Any] | None
    units: list[tuple[str, int]]
    todo: list[tuple[str, int]]
    done_keys: set[tuple[str, int]]
    replace_keys: set[tuple[str, int]]
    attach_keys: set[tuple[str, int]]
    retried_keys: set[tuple[str, int]]
    total_units: int
    completed_count: int
    skipped_count: int
    retried_count: int


def validate_task_budget(max_tasks: int | None, *, replace_slot: bool = False) -> None:
    """Validate the per-invocation budget before planning or probing."""
    if max_tasks is not None and (
        not isinstance(max_tasks, int) or isinstance(max_tasks, bool) or max_tasks < 1
    ):
        raise ConfigError(
            "invalid_override",
            "max_tasks must be an integer ≥ 1",
            location="--max-tasks",
        )
    if max_tasks is not None and replace_slot:
        raise ConfigError(
            "invalid_override",
            "--max-tasks cannot be combined with --replace-slot",
            location="--max-tasks",
        )


def task_for_probe(package: str, layout: str, task_ids: list[str]) -> str:
    """The one task ``--probe`` locks. Harbor single-task directories omit ``--task``."""
    from ageval.harbor.layout import LAYOUT_HARBOR, require_layout, resolve_harbor_probe_task

    chosen = require_layout(layout)
    if chosen != LAYOUT_HARBOR:
        if len(task_ids) != 1:
            raise ConfigError("invalid_override", "probe requires --task", location="--task")
        return task_ids[0]
    root = resolve_dataset_root(package, layout=chosen)
    return resolve_harbor_probe_task(root, task_ids)


def plan_suite_run(
    dataset_ref: str | Path,
    *,
    task_id: str | None = None,
    task_ids: list[str] | None = None,
    max_concurrent_tasks: int | None = None,
    max_tasks: int | None = None,
    n_attempts: int | None = None,
    suite_run_id: str | None = None,
    layout: str = "ageval",
) -> SuitePlan:
    """Build a suite plan from Dataset root/ref and optional single-task filter.

    Parameters
    ----------
    n_attempts:
        Always-k sample budget per task (CLI / job only). Default 1.
        Does **not** change package identity or fingerprint.
    suite_run_id:
        When resuming, reuse an existing suite run id.
    """
    from ageval.harbor.layout import (
        LAYOUT_HARBOR,
        filter_harbor_tasks,
        open_harbor_root,
        require_layout,
    )

    layout = require_layout(layout)
    validate_task_budget(max_tasks)
    selected = [item.strip() for item in (task_ids or []) if item and str(item).strip()]
    if task_id and str(task_id).strip():
        one = str(task_id).strip()
        if one not in selected:
            selected.append(one)
    if layout != LAYOUT_HARBOR and len(selected) > 1:
        raise ConfigError(
            "invalid_override",
            "repeatable --task is only valid with --layout harbor",
            location="--task",
        )
    root = resolve_dataset_root(dataset_ref, layout=layout)
    if layout == LAYOUT_HARBOR:
        opened = open_harbor_root(root)
        man = opened.manifest
        ids = filter_harbor_tasks(opened, selected)
    else:
        man = load_dataset_manifest(root)
        if selected:
            from ageval.config.dataset import resolve_task

            resolve_task(root, selected[0], manifest=man)
            ids = [selected[0]]
        else:
            ids = list_tasks(root, manifest=man)

    k = 1 if n_attempts is None else n_attempts
    if not isinstance(k, int) or isinstance(k, bool) or k < 1:
        raise ConfigError(
            "invalid_override",
            "n_attempts must be an integer ≥ 1",
            location="--n-attempts",
        )

    n = max_concurrent_tasks
    if n is None:
        if man.defaults and man.defaults.max_concurrent_tasks is not None:
            n = man.defaults.max_concurrent_tasks
        else:
            n = 1
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ConfigError(
            "invalid_override",
            "max_concurrent_tasks must be an integer ≥ 1",
            location="--max-concurrent-tasks",
        )
    # Single unit (one task × one attempt): concurrency is irrelevant → force 1.
    # Multi-attempt or multi-task: keep pool size so parallel only speeds wall time.
    if len(ids) == 1 and k == 1:
        n = 1

    plan = SuitePlan(
        dataset_id=man.dataset_id,
        dataset_version=man.version,
        dataset_root=root,
        task_ids=ids,
        max_concurrent_tasks=n,
        n_attempts=k,
        layout=layout,
        max_tasks=max_tasks,
    )
    if suite_run_id is not None and str(suite_run_id).strip():
        plan.suite_run_id = str(suite_run_id).strip()
    return plan


def suite_dir_for(plan: SuitePlan) -> Path:
    return document.suite_dir(plan.dataset_root, plan.suite_run_id)


def suite_summary_path(dataset_root: Path, suite_run_id: str) -> Path:
    return document.summary_path(dataset_root.expanduser().resolve(strict=False), suite_run_id)


def is_suite_run_locator(
    run_id: str,
    *,
    dataset_root: Path | str | None = None,
    control_kind: str | None = None,
) -> bool:
    """True if *run_id* names a suite job.

    Detection (any):
    - ControlStore payload ``kind == suite``
    - Directory ``.ageval/suite-runs/<run_id>`` under *dataset_root*
    """
    rid = str(run_id or "").strip()
    if not rid:
        return False
    if str(control_kind or "").strip() == "suite":
        return True
    if dataset_root is None:
        return False
    root = Path(dataset_root).expanduser().resolve(strict=False)
    return document.suite_dir(root, rid).is_dir()


def load_suite_summary(dataset_root: Path, suite_run_id: str) -> dict[str, Any]:
    """Load an existing suite ``summary.json`` or raise ConfigError."""
    return document.load_suite_summary(dataset_root, suite_run_id)


def extract_run_id(dataset_root: Path, *candidates: object) -> str | None:
    """Extract Attempt ``run_id`` (directory name under ``.ageval/runs/``).

    Suite summary only stores ``run_id``; local path is always
    ``{dataset_root}/.ageval/runs/{run_id}/``. Host absolute paths must not appear.
    """
    root = dataset_root.expanduser().resolve(strict=False)
    for raw in candidates:
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        path = Path(text)
        name = path.name
        # Bare id, ``.ageval/runs/<id>``, or ``.../runs/<id>``
        if (
            name.startswith("sha256_")
            and "_run_" in name
            and ("/" not in text.rstrip("/") or "runs" in path.parts or text.startswith(".ageval/"))
        ):
            return name
        try:
            abs_path = path if path.is_absolute() else (root / path)
            abs_path = abs_path.resolve(strict=False)
            rel = abs_path.relative_to(root)
            parts = rel.parts
            if len(parts) >= 3 and parts[0] == ".ageval" and parts[1] == "runs":
                return parts[2]
        except (ValueError, OSError):
            parts = path.parts
            if "runs" in parts:
                idx = parts.index("runs")
                if idx + 1 < len(parts):
                    return parts[idx + 1]
            if name.startswith("sha256_") and "_run_" in name:
                return name
    return None


def planned_units(plan: SuitePlan) -> list[tuple[str, int]]:
    """Expand Always-k units: ``(task_id, attempt_index)`` for index in ``0..k-1``."""
    return [(tid, i) for tid in plan.task_ids for i in range(plan.n_attempts)]


def is_cancelled_placeholder(row: Mapping[str, object]) -> bool:
    """Synthetic suite-cancel rows (never ran) — retriable on resume."""
    if is_suspended_row(row):
        return False
    if str(row.get("phase") or "") == "cancelled":
        return True
    return str(row.get("error") or "") == "suite_cancelled"


def is_suspended_row(row: Mapping[str, object]) -> bool:
    """In-flight unit left unsealed by preempt. Resume attaches the same Attempt."""
    if str(row.get("phase") or "") == "preempted":
        return True
    return str(row.get("status") or "").strip().lower() == "suspended"


def existing_attempt_keys(attempts: Sequence[Mapping[str, Any]]) -> set[tuple[str, int]]:
    """Keys of finished attempts that resume must **not** re-run.

    Suite-cancel placeholders (``phase: cancelled`` / ``error: suite_cancelled``)
    are **excluded** so ``--resume-suite`` can top up Always-k samples; otherwise
    pass@k / pass^k stay permanently deflated.
    """
    keys: set[tuple[str, int]] = set()
    for row in attempts:
        if is_cancelled_placeholder(row) or is_suspended_row(row):
            continue
        tid, idx = slot_key(row)
        if not tid:
            continue
        keys.add((tid, idx))
    return keys


def error_attempt_keys(attempts: Sequence[Mapping[str, Any]]) -> set[tuple[str, int]]:
    """Ordinary finished ERROR slots. Recoverable invoke errors resume in place."""
    keys: set[tuple[str, int]] = set()
    for row in attempts:
        if is_cancelled_placeholder(row):
            continue
        if str(row.get("status") or "").upper() != "ERROR":
            continue
        if is_recoverable_agent_invoke_error(row.get("error")):
            continue
        tid, idx = slot_key(row)
        if not tid:
            continue
        keys.add((tid, idx))
    return keys


def recoverable_invoke_keys(attempts: Sequence[Mapping[str, Any]]) -> set[tuple[str, int]]:
    """Fatal invoke ERROR slots that plain or retry resume attaches in place."""
    keys: set[tuple[str, int]] = set()
    for row in attempts:
        if is_cancelled_placeholder(row):
            continue
        if str(row.get("status") or "").upper() != "ERROR":
            continue
        if not is_recoverable_agent_invoke_error(row.get("error")):
            continue
        tid, idx = slot_key(row)
        if tid:
            keys.add((tid, idx))
    return keys


def assert_replace_slots(
    plan: SuitePlan,
    existing: Sequence[Mapping[str, Any]],
    old_summary: Mapping[str, object],
    replace: set[tuple[str, int]],
    overrides: dict[str, Any] | None,
    profiles_path: Path | str | None,
) -> None:
    """Fail closed: named slot must exist; binding family must match the suite."""
    finished = existing_attempt_keys(existing)
    planned = set(plan.task_ids)
    for tid, idx in sorted(replace):
        if tid not in planned:
            raise ConfigError(
                "suite_replace_slot_missing",
                f"replace-slot task is not in this resume filter: {tid}",
                location="--task",
            )
        if (tid, idx) not in finished:
            raise ConfigError(
                "suite_replace_slot_missing",
                f"no finished slot {tid}[{idx}] to replace",
                location="--replace-slot",
            )
    old_fp = old_summary.get("config_fingerprint")
    if not isinstance(old_fp, str) or not old_fp.strip():
        return
    fp_rows = [{"task_id": a.get("task_id"), "run_id": a.get("run_id")} for a in existing]
    new_cfg = collect_suite_config(
        plan.dataset_root,
        fp_rows,
        overrides=overrides,
        task_ids=list(plan.task_ids),
        profiles_path=profiles_path,
        layout=plan.layout,
    )
    new_fp = new_cfg.get("config_fingerprint")
    if str(new_fp or "") != old_fp:
        raise ConfigError(
            "suite_replace_fingerprint_mismatch",
            "replace-slot requires the same config_fingerprint / job overlay",
            location="--profiles",
        )


def prepare_execution_plan(
    plan: SuitePlan,
    *,
    resume: bool,
    replace_slots: set[tuple[str, int]] | None,
    retry_errors: bool,
    overrides: dict[str, Any] | None,
    profiles_path: Path | str | None,
    is_settled: Callable[[Path, str], bool],
    clear_stop_flags: Callable[[Path, str], None],
) -> ExecutionPlan:
    """Resolve resume state, slot replacements, retry-error selection, and ``--max-tasks`` slice."""
    validate_task_budget(plan.max_tasks, replace_slot=bool(replace_slots))
    suite_dir_for(plan).mkdir(parents=True, exist_ok=True)

    replace = {(str(t), int(i)) for t, i in (replace_slots or set()) if str(t)}
    if replace and not resume:
        raise ConfigError(
            "suite_replace_requires_resume",
            "replace-slot requires --resume-suite",
            location="--replace-slot",
        )
    if retry_errors and not resume:
        raise ConfigError(
            "suite_retry_errors_requires_resume",
            "retry-errors requires --resume-suite",
            location="--retry-errors",
        )

    existing: list[dict[str, Any]] = []
    old_summary: dict[str, Any] | None = None
    if resume:
        if replace:
            if not is_settled(plan.dataset_root, plan.suite_run_id):
                raise ConfigError(
                    "suite_in_progress",
                    "cannot replace a slot while the suite is in progress "
                    "or a cancel or preempt request is set",
                    location=str(suite_dir_for(plan)),
                )
        else:
            # Allow re-scheduling after a previous cancel or preempt.
            clear_stop_flags(plan.dataset_root, plan.suite_run_id)
        old_summary = load_suite_summary(plan.dataset_root, plan.suite_run_id)
        raw_attempts = old_summary.get("attempts")
        if isinstance(raw_attempts, list) and raw_attempts:
            existing = [dict(a) for a in raw_attempts if isinstance(a, Mapping)]
        else:
            legacy_tasks = old_summary.get("tasks")
            if isinstance(legacy_tasks, list):
                existing = flatten_legacy_tasks_as_attempts(
                    [t for t in legacy_tasks if isinstance(t, Mapping)]
                )
        if replace:
            assert_replace_slots(plan, existing, old_summary, replace, overrides, profiles_path)

    done_keys = existing_attempt_keys(existing)
    if replace:
        done_keys -= replace
    units = planned_units(plan)
    for slot in replace:
        if slot[0] in plan.task_ids and slot not in units:
            units.append(slot)
    attach_keys = recoverable_invoke_keys(existing) & set(units)
    attach_keys -= replace
    done_keys -= attach_keys
    retried_keys: set[tuple[str, int]] = set()
    if retry_errors:
        retried_keys = error_attempt_keys(existing) & set(units)
        done_keys -= retried_keys
    todo = [(tid, idx) for tid, idx in units if (tid, idx) not in done_keys]

    candidate_ids = list(plan.task_ids)
    effective_plan = plan
    if plan.max_tasks is not None:
        # Select distinct unfinished tasks before workers claim any slots. A
        # partially settled task keeps every remaining Always-k slot in scope.
        selected_ids = list(dict.fromkeys(tid for tid, _ in todo))[: plan.max_tasks]
        selected_set = set(selected_ids)
        todo = [slot for slot in todo if slot[0] in selected_set]
        units = [slot for slot in units if slot[0] in selected_set]
        retried_keys.intersection_update(todo)
        effective_plan = replace_plan(plan, task_ids=selected_ids)

    total_units = max(len(units), len(todo) + len(done_keys & set(units)))
    completed_count = len(done_keys & set(units)) if resume else 0
    return ExecutionPlan(
        plan=effective_plan,
        candidate_ids=candidate_ids,
        existing=existing,
        old_summary=old_summary,
        units=units,
        todo=todo,
        done_keys=done_keys,
        replace_keys=replace,
        attach_keys=attach_keys,
        retried_keys=retried_keys,
        total_units=total_units,
        completed_count=completed_count,
        skipped_count=completed_count,
        retried_count=len(retried_keys),
    )
