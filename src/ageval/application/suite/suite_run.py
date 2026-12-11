"""Dataset suite run: thin public entry point orchestrating planner -> runner -> settlement.

Orthogonal to Campaign (parameter matrix on one task). Application-layer only;
does not invent suite-level PASS.

``n_attempts`` / k-attempt and resume are **CLI / job** parameters only — never
package identity or ``config_fingerprint`` inputs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ageval.application.composition import build_run_attempt
from ageval.application.suite.planner import (
    SuitePlan as SuitePlan,
)
from ageval.application.suite.planner import (
    extract_run_id as extract_run_id,
)
from ageval.application.suite.planner import (
    is_suite_run_locator as is_suite_run_locator,
)
from ageval.application.suite.planner import (
    load_suite_summary as load_suite_summary,
)
from ageval.application.suite.planner import (
    plan_suite_run as plan_suite_run,
)
from ageval.application.suite.planner import (
    planned_units as planned_units,
)
from ageval.application.suite.planner import (
    prepare_execution_plan,
)
from ageval.application.suite.planner import (
    suite_dir_for as suite_dir_for,
)
from ageval.application.suite.planner import (
    suite_summary_path as suite_summary_path,
)
from ageval.application.suite.planner import (
    task_for_probe as task_for_probe,
)
from ageval.application.suite.planner import (
    validate_task_budget as validate_task_budget,
)
from ageval.application.suite.runner import (
    cancel_request_path as cancel_request_path,
)
from ageval.application.suite.runner import (
    clear_suite_cancel as clear_suite_cancel,
)
from ageval.application.suite.runner import (
    clear_suite_stop_flags,
    execute_worker_pool,
    make_emitter,
)
from ageval.application.suite.runner import (
    get_inflight_peak as get_inflight_peak,
)
from ageval.application.suite.runner import (
    is_suite_cancel_requested as is_suite_cancel_requested,
)
from ageval.application.suite.runner import (
    request_suite_cancel as request_suite_cancel,
)
from ageval.application.suite.runner import (
    reset_inflight_metrics as reset_inflight_metrics,
)
from ageval.application.suite.runner import (
    suite_is_settled as suite_is_settled,
)
from ageval.application.suite.settlement import (
    ProgressCallback as ProgressCallback,
)
from ageval.application.suite.settlement import (
    settle_suite_run,
)
from ageval.runtime.preempt import (
    is_suite_preempt_requested as is_suite_preempt_requested,
)
from ageval.runtime.preempt import (
    request_suite_preempt as request_suite_preempt,  # noqa: F401 — CLI via build_suite_runner
)


async def execute_suite_run(
    plan: SuitePlan,
    *,
    overrides: dict[str, Any] | None = None,
    run_fn: Callable[..., Awaitable[tuple[int, Any]]] | None = None,
    profiles_path: Path | str | None = None,
    resume: bool = False,
    replace_slots: set[tuple[str, int]] | None = None,
    retry_errors: bool = False,
    on_progress: ProgressCallback | None = None,
    keep_workspace: bool = False,
    keep_recovery_state: bool = False,
    keep_vendor_raw: bool = False,
    allow_prepare: bool = False,
) -> dict[str, Any]:
    """Execute the suite. A bound live share is patched on the same token.

    Sync failures stay on the sidecar and do not change the suite result.
    """
    from ageval.application.registry_ops.live_share import (
        push_suite_share,
        start_live_share_heartbeat,
    )

    stop_heartbeat = start_live_share_heartbeat(plan.dataset_root, plan.suite_run_id)
    try:
        return await _execute_suite_run(
            plan,
            overrides=overrides,
            run_fn=run_fn,
            profiles_path=profiles_path,
            resume=resume,
            replace_slots=replace_slots,
            retry_errors=retry_errors,
            on_progress=on_progress,
            keep_workspace=keep_workspace,
            keep_recovery_state=keep_recovery_state,
            keep_vendor_raw=keep_vendor_raw,
            allow_prepare=allow_prepare,
        )
    finally:
        stop_heartbeat()
        await asyncio.to_thread(
            push_suite_share,
            plan.dataset_root,
            plan.suite_run_id,
            include_files=True,
        )


async def _execute_suite_run(
    plan: SuitePlan,
    *,
    overrides: dict[str, Any] | None = None,
    run_fn: Callable[..., Awaitable[tuple[int, Any]]] | None = None,
    profiles_path: Path | str | None = None,
    resume: bool = False,
    replace_slots: set[tuple[str, int]] | None = None,
    retry_errors: bool = False,
    on_progress: ProgressCallback | None = None,
    keep_workspace: bool = False,
    keep_recovery_state: bool = False,
    keep_vendor_raw: bool = False,
    allow_prepare: bool = False,
) -> dict[str, Any]:
    """Orchestrate planner -> worker pool -> settlement for one suite invocation."""
    reset_inflight_metrics()
    exec_plan = prepare_execution_plan(
        plan,
        resume=resume,
        replace_slots=replace_slots,
        retry_errors=retry_errors,
        overrides=overrides,
        profiles_path=profiles_path,
        is_settled=suite_is_settled,
        clear_stop_flags=clear_suite_stop_flags,
    )
    emit = make_emitter(on_progress)
    outcome = await execute_worker_pool(
        exec_plan,
        run_fn=run_fn or build_run_attempt(),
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
    return settle_suite_run(
        exec_plan,
        new_results=outcome.new_results,
        skipped_cancelled=outcome.skipped_cancelled,
        completed_count=outcome.completed_count,
        cancelled=outcome.cancelled,
        preempting=outcome.preempting,
        cancel_requested=is_suite_cancel_requested(plan.dataset_root, plan.suite_run_id),
        preempt_requested=is_suite_preempt_requested(plan.dataset_root, plan.suite_run_id),
        inflight_peak=outcome.inflight_peak,
        created_at=outcome.created_at,
        resume=resume,
        retry_errors=retry_errors,
        overrides=overrides,
        profiles_path=profiles_path,
        emit=emit,
    )
