"""run phase: hand control to the task's own ``run.py``, in a child process.

The control plane never imports task code. Agent invocations travel back over
the Agent Service socket, so the task gets a session without ever holding a
credential or the box handle.
"""

from __future__ import annotations

import inspect
from typing import Any

from ageval.attempt.artifact_harvest import harvest_workspace_artifacts
from ageval.attempt.ctx import AttemptCtx
from ageval.attempt.emit import emit
from ageval.attempt.recover import mark_attempt_preempted
from ageval.evaluation.error_record import RecordedError, message_from_envelope
from ageval.model.errors import FATAL_INVOKE_TITLE
from ageval.plugins.slots import AFTER_RUN, BEFORE_RUN
from ageval.runtime.preempt import AttemptSuspended, preempt_blocks_task

PHASE = "run"


# Worker envelope when the run clock kills the task process. Not a verdict.
_RUN_WORKER_TIMEOUT = "task_run_timeout"


async def run(ctx: AttemptCtx) -> None:
    ctx.phase = PHASE
    ctx.arm_phase_budget("wall_time_seconds")
    if ctx.phase_budget_exhausted():
        ctx.note_limit_reached("wall_time_seconds")
    await emit(ctx, BEFORE_RUN)
    try:
        try:
            if ctx.phase_budget_exhausted() and ctx.limit_name() == "wall_time_seconds":
                outcome = {"ok": False, "error": "wall_time_exceeded"}
            elif getattr(ctx, "replay_plan", None) is not None:
                from ageval.attempt.replay_exec import execute_recorded_actions

                outcome = await execute_recorded_actions(ctx)
            else:
                outcome = await _run_task_entry(ctx)
        except Exception as exc:
            # A limit already enforced ends the phase without phase_failed.
            # The worker exception stays on the task_run fact; evaluate still runs.
            if ctx.limit_name() is None:
                _raise_fatal_invoke(ctx)
                raise
            outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(outcome, dict):
            outcome = {"ok": False, "error": "task_run_failed"}
        if outcome.get("error") == _RUN_WORKER_TIMEOUT:
            ctx.note_limit_reached("wall_time_seconds")
        ctx.record_fact("task_run", outcome)
        if ctx.limit_name() is None and _suspend_for_preempt(ctx, outcome):
            mark_attempt_preempted(ctx)
            raise AttemptSuspended()
        if ctx.limit_name() is None:
            _raise_fatal_invoke(ctx)
            if outcome.get("ok") is not True:
                title = str(outcome.get("error") or "task_run_failed")
                raise RecordedError(title, message_from_envelope(outcome))
    finally:
        if ctx.agent_service is not None:
            await _seal_run_agent_service(ctx)
        if ctx.mcp_runtime is not None:
            mcp_errors = await _seal_run_mcp(ctx)
            ctx.record_fact(
                "mcp_servers_sealed",
                {"ok": not mcp_errors, **({"errors": mcp_errors} if mcp_errors else {})},
            )
        # Solver writers cannot write after this point. Harvest still runs, and
        # seal_run is recorded only after that copy succeeds.
        ctx.mark_writers_stopped()
    await _publish_wall_timeout_meta(ctx)
    await harvest_workspace_artifacts(ctx)
    if getattr(ctx, "replay_plan", None) is not None:
        from ageval.attempt.replay_exec import note_artifact_divergence

        note_artifact_divergence(ctx)
    _log_seal_run(ctx)
    await emit(ctx, AFTER_RUN)
    _raise_fatal_recovery(ctx)


async def _publish_wall_timeout_meta(ctx: AttemptCtx) -> None:
    """Synthesize run-meta when the wall clock killed the task worker.

    The task publishes run-meta only after its agent invoke returns; a wall-clock
    SIGKILL interrupts it first, so evaluate would raise missing_evaluation_input
    (ERROR) instead of grading a wall-exhausted FAIL. Write a synthetic run-meta
    (ok=false) for a declared run-meta artifact so the evaluator still grades.
    """
    if ctx.limit_name() != "wall_time_seconds":
        return
    lock = getattr(ctx, "lock", None)
    host = getattr(ctx, "host", None)
    if lock is None or host is None:
        return
    import contextlib
    import json
    import os
    import tempfile
    from pathlib import Path

    from ageval.config.model import thaw
    from ageval.environments.protocol import ARTIFACTS_PATH

    refs = thaw(getattr(lock, "resolved_references", None) or {})
    declared = refs.get("artifacts") if isinstance(refs, dict) else None
    if not isinstance(declared, list):
        return
    if not any(isinstance(i, dict) and str(i.get("id")) == "run-meta" for i in declared):
        return
    meta = {
        "ok": False,
        "error": "wall_time_exceeded",
        "text_len": 0,
        "seeded": [],
        "upstream_task_id": None,
    }
    fd, tmp = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(meta, fh)
        await host.upload(Path(tmp), f"{ARTIFACTS_PATH}/run-meta.json")
        ctx.record_fact("wall_timeout_meta_published", {"artifact": "run-meta"})
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _log_seal_run(ctx: AttemptCtx) -> None:
    log = ctx.activity
    if log is None or log.has_completed_phase("seal_run"):
        return
    log.append(
        request_id="phase_seal_run",
        kind="phase",
        status="completed",
        payload={
            "phase": "seal_run",
            "elapsed_ms": ctx.active_elapsed_ms(),
            "limit_reached": ctx.limit_name(),
            "checkpoint_seq": None,
        },
    )


def _raise_fatal_recovery(ctx: AttemptCtx) -> None:
    service = ctx.agent_service
    parent = getattr(service, "service", None) if service is not None else None
    fatal = getattr(parent, "fatal_error", None)
    if not isinstance(fatal, str) or not fatal:
        return
    raise RecordedError(fatal, fatal)


def _raise_fatal_invoke(ctx: AttemptCtx) -> None:
    service = ctx.agent_service
    parent = getattr(service, "service", None) if service is not None else None
    marker = getattr(parent, "fatal_invoke", None)
    if isinstance(marker, tuple) and len(marker) == 2 and isinstance(marker[0], str) and marker[0]:
        detail = marker[1] if isinstance(marker[1], str) and marker[1] else marker[0]
        raise RecordedError(FATAL_INVOKE_TITLE, detail)


def _suspend_for_preempt(ctx: AttemptCtx, outcome: dict[str, object]) -> bool:
    """Stop before evaluate when preempt closed this unit cleanly.

    ``task_worker_no_result`` stays an ordinary ERROR. A wall-clock limit still
    grades. A script failure still seals.
    """
    if outcome.get("error") == "task_worker_no_result":
        return False
    if outcome.get("preempted") is True:
        return True
    suite_run_id = getattr(ctx, "suite_run_id", None)
    if not isinstance(suite_run_id, str) or not suite_run_id:
        return False
    task_id = getattr(getattr(ctx, "lock", None), "task_id", None)
    if not isinstance(task_id, str) or not task_id:
        return False
    if not preempt_blocks_task(ctx.dataset_root, suite_run_id, task_id):
        return False
    return outcome.get("ok") is True


async def _run_task_entry(ctx: AttemptCtx) -> dict[str, object]:
    from ageval.runtime.task_launch import launch_task_worker

    return await launch_task_worker(ctx)


async def _seal_run_agent_service(ctx: AttemptCtx) -> None:
    seal = getattr(ctx.agent_service, "seal_run", None)
    if callable(seal):
        await _maybe_await(seal())
        return
    stop = getattr(ctx.agent_service, "stop", None)
    if stop is None:
        return
    await _maybe_await(stop())


async def _seal_run_mcp(ctx: AttemptCtx) -> list[str]:
    seal = getattr(ctx.mcp_runtime, "seal_run", None)
    if callable(seal):
        result = seal()
        if inspect.isawaitable(result):
            awaited = await result
            return list(awaited) if isinstance(awaited, list) else []
        return list(result) if isinstance(result, list) else []
    stop = getattr(ctx.mcp_runtime, "stop", None)
    if callable(stop):
        await _maybe_await(stop())
    return []


async def _maybe_await(result: Any) -> None:
    if inspect.isawaitable(result):
        await result
