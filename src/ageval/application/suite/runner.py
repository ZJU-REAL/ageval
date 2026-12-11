"""Concurrent suite worker pool, cancel/preempt control flags, and unit execution.

Owns runtime scheduling after ``planner.prepare_execution_plan`` and before
``settlement.settle_suite_run``:
- ``cancel.requested`` flag helpers and ``suite_is_settled``
- In-flight concurrency instrumentation
- Single-unit execution (``run_one``)
- Concurrent claim pool with cancel/preempt handling and live progress emission
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ageval.application.suite import document
from ageval.application.suite.planner import ExecutionPlan, SuitePlan, extract_run_id
from ageval.application.suite.settlement import (
    ProgressCallback,
    write_live_snapshot,
    write_suite_progress,
)
from ageval.attempt.ctx import PhaseObserver
from ageval.config.errors import ConfigError
from ageval.evaluation.error_record import error_record_from_exception
from ageval.model.errors import ModelConfigError
from ageval.plugins.errors import PluginContractError
from ageval.runtime.preempt import (
    clear_suite_preempt,
    is_suite_preempt_requested,
    preempt_blocks_task,
    preempt_stops_suite,
)

_FINISHED_PROGRESS = frozenset(
    {"complete", "completed", "finished", "done", "cancelled", "canceled"}
)

# Instrumentation for tests: peaks concurrent in-flight workers.
_inflight_lock = asyncio.Lock()
_inflight_current = 0
_inflight_peak = 0


def reset_inflight_metrics() -> None:
    global _inflight_current, _inflight_peak
    _inflight_current = 0
    _inflight_peak = 0


def get_inflight_peak() -> int:
    return _inflight_peak


def cancel_request_path(dataset_root: Path, suite_run_id: str) -> Path:
    return (
        document.suite_dir(dataset_root.expanduser().resolve(strict=False), suite_run_id)
        / "cancel.requested"
    )


def is_suite_cancel_requested(dataset_root: Path, suite_run_id: str) -> bool:
    return cancel_request_path(dataset_root, suite_run_id).is_file()


def request_suite_cancel(dataset_root: Path, suite_run_id: str) -> Path:
    """Create cancel.requested so the suite loop stops starting new units."""
    path = cancel_request_path(dataset_root, suite_run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "ageval.suite.cancel/1",
                "suite_run_id": suite_run_id,
                "requested_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def clear_suite_cancel(dataset_root: Path, suite_run_id: str) -> bool:
    """Remove cancel.requested (e.g. before resume so the job can schedule again)."""
    path = cancel_request_path(dataset_root, suite_run_id)
    if not path.is_file():
        return False
    path.unlink(missing_ok=True)
    return True


def clear_suite_stop_flags(dataset_root: Path, suite_run_id: str) -> None:
    """Clear both cancel and preempt flags before re-scheduling a resumed suite."""
    clear_suite_cancel(dataset_root, suite_run_id)
    clear_suite_preempt(dataset_root, suite_run_id)


def suite_is_settled(dataset_root: Path, suite_run_id: str) -> bool:
    """True when the suite is not in-flight and has no pending stop request."""
    if is_suite_cancel_requested(dataset_root, suite_run_id):
        return False
    if is_suite_preempt_requested(dataset_root, suite_run_id):
        return False
    progress_path = (
        document.suite_dir(dataset_root.expanduser().resolve(strict=False), suite_run_id)
        / "progress.json"
    )
    if not progress_path.is_file():
        return True
    try:
        data = json.loads(progress_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    status = str(data.get("status") or "").strip().lower()
    return status in _FINISHED_PROGRESS


@dataclass
class RunOutcome:
    new_results: list[dict[str, object]]
    skipped_cancelled: list[dict[str, object]]
    completed_count: int
    cancelled: bool
    preempting: bool
    inflight_peak: int
    created_at: str | None


def _copy_error(error: object) -> dict[str, object] | None:
    if not isinstance(error, Mapping):
        return None
    phase = error.get("phase")
    title = error.get("title")
    message = error.get("message")
    return {
        "phase": phase if isinstance(phase, str) else None,
        "title": str(title or ""),
        "message": message if isinstance(message, str) else "",
    }


def _phase_forwarder(
    on_progress: ProgressCallback | None,
    task_id: str,
    attempt_index: int,
) -> PhaseObserver | None:
    """Wrap a unit's attempt observer into ``unit_phase`` progress events."""
    if on_progress is None:
        return None

    def observe(event: str, phase: str) -> None:
        if event != "started":
            return
        on_progress(
            {
                "type": "unit_phase",
                "task_id": task_id,
                "attempt_index": attempt_index,
                "phase": phase,
            }
        )

    return observe


def _cancelled_row(tid: str, idx: int) -> dict[str, object]:
    return {
        "task_id": tid,
        "attempt_index": idx,
        "exit_code": 2,
        "status": "ERROR",
        "score": None,
        "limit": None,
        "metrics": {},
        "run_id": None,
        "digest": None,
        "error": "suite_cancelled",
        "phase_timing": None,
        "duration": None,
        "phase": "cancelled",
    }


async def run_one(
    plan: SuitePlan,
    task_id: str,
    attempt_index: int,
    *,
    overrides: dict[str, Any] | None,
    run_fn: Callable[..., Awaitable[Any]],
    profiles_path: Path | str | None = None,
    keep_workspace: bool = False,
    keep_recovery_state: bool = False,
    keep_vendor_raw: bool = False,
    on_phase: PhaseObserver | None = None,
    on_progress: ProgressCallback | None = None,
    allow_prepare: bool = False,
    recover_unsealed: bool = False,
    resume_recorded_invoke_error: bool = False,
) -> dict[str, Any]:
    """Run one (task_id, attempt_index) unit. Concurrency is owned by the claim pool."""
    global _inflight_current, _inflight_peak
    async with _inflight_lock:
        _inflight_current += 1
        _inflight_peak = max(_inflight_peak, _inflight_current)
    try:
        code, result = await run_fn(
            plan.dataset_root,
            task_id,
            overrides=overrides,
            profiles_path=profiles_path,
            keep_workspace=keep_workspace,
            keep_recovery_state=keep_recovery_state,
            keep_vendor_raw=keep_vendor_raw,
            on_phase=on_phase,
            on_progress=on_progress,
            attempt_index=attempt_index,
            layout=plan.layout,
            suite_run_id=plan.suite_run_id,
            recover_unsealed=recover_unsealed,
            resume_recorded_invoke_error=resume_recorded_invoke_error,
            **({"allow_prepare": True} if allow_prepare else {}),
        )
        status = getattr(result, "status", None) or "ERROR"
        run_id = extract_run_id(
            plan.dataset_root,
            getattr(result, "evidence_path", None),
            getattr(result, "logs", None),
        )
        raw_metrics = getattr(result, "metrics", None)
        suspended = str(status).strip().lower() == "suspended" or bool(
            getattr(result, "preempted", False)
        )
        return {
            "task_id": task_id,
            "attempt_index": attempt_index,
            "exit_code": 0 if suspended else code,
            "status": "suspended" if suspended else status,
            "score": None if suspended else getattr(result, "score", None),
            "limit": getattr(result, "limit", None),
            "metrics": {}
            if suspended
            else (dict(raw_metrics) if isinstance(raw_metrics, dict) else {}),
            "run_id": run_id,
            "error": None
            if suspended or code != 2
            else _copy_error(getattr(result, "error", None)),
            "phase": "preempted" if suspended else "terminal",
            "fork": bool(getattr(result, "fork", None)),
            "replay": bool(getattr(result, "replay", None)),
        }
    except (ConfigError, ModelConfigError, PluginContractError) as exc:
        return _error_row(task_id, attempt_index, exc)
    except Exception as exc:  # noqa: BLE001
        return _error_row(task_id, attempt_index, exc)
    finally:
        async with _inflight_lock:
            _inflight_current -= 1


def _error_row(task_id: str, attempt_index: int, exc: Exception) -> dict[str, object]:
    return {
        "task_id": task_id,
        "attempt_index": attempt_index,
        "exit_code": 2,
        "status": "ERROR",
        "score": None,
        "limit": None,
        "metrics": {},
        "run_id": None,
        "digest": None,
        "error": error_record_from_exception(exc, phase=None),
        "phase_timing": None,
        "duration": None,
        "phase": "error",
    }


def make_emitter(on_progress: ProgressCallback | None) -> ProgressCallback:
    def _emit(event: dict[str, Any]) -> None:
        if on_progress is not None:
            with contextlib.suppress(OSError, RuntimeError, ValueError, TypeError):
                on_progress(event)

    return _emit


class _SuiteWorkerPool:
    """Bounded claim-pool scheduler with cancel/preempt checks and live snapshots."""

    def __init__(
        self,
        exec_plan: ExecutionPlan,
        *,
        run_fn: Callable[..., Awaitable[Any]],
        overrides: dict[str, Any] | None,
        profiles_path: Path | str | None,
        resume: bool,
        on_progress: ProgressCallback | None,
        emit: ProgressCallback,
        keep_workspace: bool,
        keep_recovery_state: bool,
        keep_vendor_raw: bool,
        allow_prepare: bool,
    ) -> None:
        self._exec_plan = exec_plan
        self._plan = exec_plan.plan
        self._run_fn = run_fn
        self._overrides = overrides
        self._profiles_path = profiles_path
        self._resume = resume
        self._on_progress = on_progress
        self._emit = emit
        self._keep_workspace = keep_workspace
        self._keep_recovery_state = keep_recovery_state
        self._keep_vendor_raw = keep_vendor_raw
        self._allow_prepare = allow_prepare

        self._todo = list(exec_plan.todo)
        self._claim_index = 0
        self._claim_lock = asyncio.Lock()
        self._progress_lock = asyncio.Lock()
        self._inflight_labels: dict[tuple[str, int], str] = {}
        self._completed_count = exec_plan.completed_count
        self._cancelled = False
        self._preempting = False
        self._new_results: list[dict[str, object]] = []
        self._skipped_cancelled: list[dict[str, object]] = []

        # ``created_at`` locks on the first write of this suite (resume keeps the
        # original) and every later rewrite — live or final — reuses it.
        self._created_at_cell: list[str] = []
        if resume and isinstance(exec_plan.old_summary, dict):
            prior_created = exec_plan.old_summary.get("created_at")
            if isinstance(prior_created, str) and prior_created.strip():
                self._created_at_cell.append(prior_created.strip())

    def _running_snapshot(self) -> list[dict[str, object]]:
        return [
            {"task_id": t, "attempt_index": i, "phase": ph}
            for (t, i), ph in self._inflight_labels.items()
        ]

    def _write_progress(
        self,
        running: list[dict[str, object]],
        *,
        status: str = "running",
    ) -> None:
        write_suite_progress(
            self._plan,
            done=self._completed_count,
            total=self._exec_plan.total_units,
            running=running,
            status=status,
            skipped=self._exec_plan.skipped_count,
            retried=self._exec_plan.retried_count,
            cancel_requested=is_suite_cancel_requested(
                self._plan.dataset_root, self._plan.suite_run_id
            ),
            preempt_requested=is_suite_preempt_requested(
                self._plan.dataset_root, self._plan.suite_run_id
            ),
        )

    async def _sync_live_share(self) -> None:
        from ageval.application.registry_ops.live_share import push_suite_share

        await asyncio.to_thread(
            push_suite_share,
            self._plan.dataset_root,
            self._plan.suite_run_id,
            include_files=True,
        )

    def _claim_stopped(self) -> str | None:
        """Why the pool must not claim another unit. Named-task preempt does not."""
        if is_suite_cancel_requested(self._plan.dataset_root, self._plan.suite_run_id):
            return "cancel"
        if preempt_stops_suite(self._plan.dataset_root, self._plan.suite_run_id):
            return "preempt"
        return None

    def _next_status(self, row: Mapping[str, object]) -> str:
        if row.get("phase") == "preempted":
            self._preempting = True
        cancel_now = is_suite_cancel_requested(self._plan.dataset_root, self._plan.suite_run_id)
        preempt_now = is_suite_preempt_requested(self._plan.dataset_root, self._plan.suite_run_id)
        if preempt_now or self._preempting:
            self._preempting = True
            if self._inflight_labels:
                return "preempting"
            if self._claim_index < len(self._todo) and not preempt_stops_suite(
                self._plan.dataset_root, self._plan.suite_run_id
            ):
                return "running"
            return "preempting"
        if cancel_now:
            self._cancelled = True
            return "cancelling"
        if self._claim_index < len(self._todo) or self._inflight_labels:
            return "running"
        return "complete"

    async def _worker(self) -> None:
        while True:
            stopped = self._claim_stopped()
            if stopped == "cancel":
                self._cancelled = True
                return
            if stopped == "preempt":
                self._preempting = True
                return
            async with self._claim_lock:
                if self._claim_index >= len(self._todo):
                    return
                tid, idx = self._todo[self._claim_index]
                self._claim_index += 1
            # Re-check after claim: do not start a unit this stop now covers.
            stopped = self._claim_stopped()
            targeted = preempt_blocks_task(self._plan.dataset_root, self._plan.suite_run_id, tid)
            if stopped is not None or targeted:
                if stopped == "preempt" or targeted:
                    self._preempting = True
                else:
                    self._cancelled = True
                async with self._progress_lock:
                    self._skipped_cancelled.append(_cancelled_row(tid, idx))
                    self._completed_count += 1
                continue

            await self._run_claimed_unit(tid, idx)

    async def _run_claimed_unit(self, tid: str, idx: int) -> None:
        async with self._progress_lock:
            self._inflight_labels[(tid, idx)] = "running"
            self._write_progress(self._running_snapshot())
            self._emit(
                {
                    "type": "unit_start",
                    "task_id": tid,
                    "attempt_index": idx,
                    "done": self._completed_count,
                    "total": self._exec_plan.total_units,
                    "running": list(self._inflight_labels.keys()),
                }
            )

        row = await run_one(
            self._plan,
            tid,
            idx,
            overrides=self._overrides,
            run_fn=self._run_fn,
            profiles_path=self._profiles_path,
            keep_workspace=self._keep_workspace,
            keep_recovery_state=self._keep_recovery_state,
            keep_vendor_raw=self._keep_vendor_raw,
            allow_prepare=self._allow_prepare,
            recover_unsealed=self._resume,
            resume_recorded_invoke_error=(tid, idx) in self._exec_plan.attach_keys,
            on_phase=_phase_forwarder(self._on_progress, tid, idx),
            on_progress=self._on_progress,
        )
        async with self._progress_lock:
            self._new_results.append(row)
            self._inflight_labels.pop((tid, idx), None)
            self._completed_count += 1
            status = self._next_status(row)
            self._write_progress(self._running_snapshot(), status=status)
            write_live_snapshot(
                self._exec_plan,
                self._new_results,
                created_at_cell=self._created_at_cell,
                status=status,
                inflight_peak=get_inflight_peak(),
            )
            self._emit(
                {
                    "type": "unit_done",
                    "task_id": tid,
                    "attempt_index": idx,
                    "status": row.get("status"),
                    "done": self._completed_count,
                    "total": self._exec_plan.total_units,
                    "duration": row.get("duration"),
                }
            )
        await self._sync_live_share()

    async def run(self) -> RunOutcome:
        initial_status = "running" if self._todo else "complete"
        self._write_progress([], status=initial_status)
        write_live_snapshot(
            self._exec_plan,
            self._new_results,
            created_at_cell=self._created_at_cell,
            status=initial_status,
            inflight_peak=get_inflight_peak(),
        )
        self._emit(
            {
                "type": "suite_start",
                "suite_run_id": self._plan.suite_run_id,
                "done": self._completed_count,
                "total": self._exec_plan.total_units,
                "todo": len(self._todo),
                "skipped": self._exec_plan.skipped_count,
                "retried": self._exec_plan.retried_count,
            }
        )

        # Pool size alone caps concurrency (no nested semaphore).
        worker_n = (
            min(self._plan.max_concurrent_tasks, max(1, len(self._todo))) if self._todo else 0
        )
        if worker_n:
            await asyncio.gather(*[asyncio.create_task(self._worker()) for _ in range(worker_n)])

        # Units never claimed because of cancel → synthetic cancelled rows.
        async with self._claim_lock:
            remaining = self._todo[self._claim_index :]
        if remaining:
            self._cancelled = True
            for tid, idx in remaining:
                self._skipped_cancelled.append(_cancelled_row(tid, idx))
                self._completed_count += 1
        if self._skipped_cancelled:
            self._new_results.extend(self._skipped_cancelled)

        return RunOutcome(
            new_results=self._new_results,
            skipped_cancelled=self._skipped_cancelled,
            completed_count=self._completed_count,
            cancelled=self._cancelled,
            preempting=self._preempting,
            inflight_peak=get_inflight_peak(),
            created_at=self._created_at_cell[0] if self._created_at_cell else None,
        )


async def execute_worker_pool(
    exec_plan: ExecutionPlan,
    *,
    run_fn: Callable[..., Awaitable[Any]],
    overrides: dict[str, Any] | None,
    profiles_path: Path | str | None,
    resume: bool,
    on_progress: ProgressCallback | None,
    emit: ProgressCallback,
    keep_workspace: bool,
    keep_recovery_state: bool,
    keep_vendor_raw: bool,
    allow_prepare: bool,
) -> RunOutcome:
    """Run all planned ``todo`` slots through a bounded worker pool."""
    pool = _SuiteWorkerPool(
        exec_plan,
        run_fn=run_fn,
        overrides=overrides,
        profiles_path=profiles_path,
        resume=resume,
        on_progress=on_progress,
        emit=emit,
        keep_workspace=keep_workspace,
        keep_recovery_state=keep_recovery_state,
        keep_vendor_raw=keep_vendor_raw,
        allow_prepare=allow_prepare,
    )
    return await pool.run()
