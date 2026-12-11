"""Typed use-case orchestration for ``ageval run``.

Owns request validation, ``--fork`` / ``--resume`` / ``--replace-slot`` /
``--retry-errors`` / Harbor routing, ``--probe`` orchestration, single-attempt
vs suite dispatch, ``ControlStore`` lifecycle updates, and exit-code mapping.
Pure Python with zero Typer or terminal presentation coupling.
"""

from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ageval.application.fork import ForkRequest
from ageval.config.env_refs import keep_recovery_state_raw
from ageval.config.errors import ConfigError
from ageval.config.overrides import parse_set_override
from ageval.control.store import ControlStore
from ageval.harbor.layout import LAYOUT_HARBOR, require_layout

if TYPE_CHECKING:
    from ageval.application.suite.planner import SuitePlan

_BOOL_TRUE = frozenset({"1", "true", "yes", "on"})
_BOOL_FALSE = frozenset({"0", "false", "no", "off"})

RunOutcomeKind = Literal["probe", "attempt", "suite"]


class SuiteRunner(Protocol):
    """Subset of ``ageval.application.suite.suite_run`` used by ``cli_run``."""

    def validate_task_budget(
        self, max_tasks: int | None, *, replace_slot: bool = False
    ) -> None: ...

    def task_for_probe(self, package: str, layout: str, task_ids: list[str]) -> str: ...

    def plan_suite_run(
        self,
        dataset_ref: str | Path,
        *,
        task_id: str | None = None,
        task_ids: list[str] | None = None,
        max_concurrent_tasks: int | None = None,
        max_tasks: int | None = None,
        n_attempts: int = 1,
        suite_run_id: str | None = None,
        layout: str = "ageval",
    ) -> SuitePlan: ...

    def execute_suite_run(
        self,
        plan: SuitePlan,
        *,
        overrides: Mapping[str, object] | None = None,
        profiles_path: Path | None = None,
        resume: bool = False,
        replace_slots: set[tuple[str, int]] | None = None,
        retry_errors: bool = False,
        on_progress: Callable[..., None] | None = None,
        keep_workspace: bool = False,
        keep_recovery_state: bool = False,
        keep_vendor_raw: bool = False,
        allow_prepare: bool = False,
    ) -> Awaitable[Mapping[str, object]]: ...


@dataclass(frozen=True)
class RunRequest:
    """Normalized inputs for one ``ageval run`` invocation."""

    package: str
    tasks: tuple[str, ...] = ()
    max_concurrent_tasks: int | None = None
    max_tasks: int | None = None
    n_attempts: int | None = None
    resume_attempt: str | None = None
    fork_attempt: str | None = None
    checkpoint: int | None = None
    resume_suite: str | None = None
    replace_slot: bool = False
    retry_errors: bool = False
    attempt_index: int | None = None
    set_overrides: tuple[str, ...] = ()
    profiles: Path | None = None
    agent: tuple[str, ...] = ()
    model: str | None = None
    allow_prepare: bool = False
    layout: str = "ageval"
    oracle: bool = False
    probe: bool = False
    keep_workspace: bool = False
    keep_recovery_state: bool | None = None
    keep_vendor_raw: bool = False
    install_dir: Path | None = None


@dataclass(frozen=True)
class RunDeps:
    """Injected application dependencies for ``execute_run``."""

    run_attempt: Callable[..., Awaitable[tuple[int, Any]]]
    probe_attempt: Callable[..., Awaitable[Mapping[str, object]]]
    dataset_checkout: Callable[..., Path]
    resolve_agent_specs: Callable[..., Path]
    suite_runner: SuiteRunner
    control_db_path: Path | None = None
    env: Mapping[str, str] | None = None


@dataclass(frozen=True)
class RunHooks:
    """Optional progress UI callbacks supplied by the CLI layer."""

    open_attempt_progress: (
        Callable[
            [str],
            AbstractContextManager[tuple[Callable[..., None] | None, Callable[..., None] | None]],
        ]
        | None
    ) = None
    open_suite_progress: (
        Callable[[SuitePlan], AbstractContextManager[Callable[..., None] | None]] | None
    ) = None


@dataclass(frozen=True)
class RunOutcome:
    """Typed outcome produced by ``execute_run`` for CLI rendering and exit."""

    kind: RunOutcomeKind
    exit_code: int
    summary: Mapping[str, object]
    task_id: str | None = None
    dataset_root: Path | None = None
    dataset_id: str | None = None
    dataset_version: str | None = None
    elapsed_ms: float | None = None


@dataclass(frozen=True)
class CliRunService:
    """Composition-root handle exposing ``ageval run`` orchestration to the CLI."""

    deps: RunDeps

    async def execute(
        self,
        request: RunRequest,
        *,
        hooks: RunHooks | None = None,
    ) -> RunOutcome:
        return await execute_run(request, self.deps, hooks=hooks)


@dataclass(frozen=True)
class ResolvedRunPlan:
    """Validated non-probe execution plan ready for dispatch."""

    package: str
    task_values: tuple[str, ...]
    profiles: Path | None
    overrides: Mapping[str, object]
    chosen_layout: str
    retain_recovery: bool
    resume_suite_id: str | None
    resume_attempt_id: str | None
    fork_request: ForkRequest | None
    replace_keys: set[tuple[str, int]] | None
    suite_plan: SuitePlan

    @property
    def is_single_attempt(self) -> bool:
        """Historical single-task JSON only when k==1 and not resuming a suite."""
        return (
            len(self.suite_plan.task_ids) == 1
            and len(self.task_values) == 1
            and self.suite_plan.n_attempts == 1
            and self.resume_suite_id is None
        )


def resolve_keep_recovery_state(
    flag: bool | None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """CLI flag wins; unset falls back to ``AGEVAL_KEEP_RECOVERY_STATE``."""
    if flag is not None:
        return flag
    raw = keep_recovery_state_raw(env).strip().lower()
    if raw == "" or raw in _BOOL_FALSE:
        return False
    if raw in _BOOL_TRUE:
        return True
    raise ConfigError(
        "invalid_override",
        "AGEVAL_KEEP_RECOVERY_STATE must be a boolean (1/0, true/false, yes/no, on/off)",
        location="AGEVAL_KEEP_RECOVERY_STATE",
    )


def build_fork_request(request: RunRequest) -> ForkRequest | None:
    """Validate ``--fork`` / ``--checkpoint`` flags and construct a ``ForkRequest``."""
    if request.fork_attempt is None and request.checkpoint is None:
        return None
    model_text = request.model.strip() if isinstance(request.model, str) else ""
    if not request.fork_attempt or request.checkpoint is None or not model_text:
        raise ConfigError(
            "invalid_override",
            "--fork requires --checkpoint and --model",
            location="--fork",
        )
    if request.resume_attempt or request.resume_suite:
        raise ConfigError(
            "fork_resume_exclusive",
            "--fork cannot be combined with --resume",
            location="--fork",
        )
    if request.agent or request.profiles is not None:
        raise ConfigError(
            "fork_harness_fixed",
            "--fork cannot change --agent or --profiles",
            location="--fork",
        )
    return ForkRequest(
        source_attempt_id=request.fork_attempt.strip(),
        checkpoint_seq=request.checkpoint,
        model=model_text,
    )


def resolve_agent_binding(
    agent: Sequence[str] | None,
    profiles: Path | None,
    model: str | None,
    *,
    resolve_agent_specs: Callable[..., Path],
) -> Path | None:
    """Validate ``--agent`` / ``--model`` / ``--profiles`` and project agent specs."""
    model_text = model.strip() if isinstance(model, str) else ""
    if model is not None and not model_text:
        raise ConfigError("invalid_override", "--model must be a non-empty string")
    if model_text and not agent:
        raise ConfigError("invalid_override", "--model requires --agent")
    if not agent:
        return profiles
    if profiles is not None:
        raise ConfigError("invalid_override", "--agent and --profiles are mutually exclusive")
    return resolve_agent_specs(list(agent), model=model_text or None)


def parse_overrides(raw_overrides: Sequence[str]) -> dict[str, object]:
    """Parse repeatable ``--set`` arguments into a pointer -> value dict."""
    overrides: dict[str, object] = {}
    for raw in raw_overrides:
        pointer, value = parse_set_override(raw)
        overrides[pointer] = value
    return overrides


def _normalize_task_values(tasks: Sequence[str]) -> tuple[str, ...]:
    return tuple(item.strip() for item in tasks if str(item).strip())


def _resolve_replace_keys(
    request: RunRequest,
    *,
    task_values: tuple[str, ...],
    resume_id: str | None,
) -> set[tuple[str, int]] | None:
    if request.replace_slot:
        if resume_id is None:
            raise ConfigError(
                "suite_replace_requires_resume",
                "replace-slot requires --resume-suite",
                location="--replace-slot",
            )
        if len(task_values) != 1:
            raise ConfigError(
                "suite_replace_requires_task",
                "replace-slot requires one --task",
                location="--replace-slot",
            )
        idx = 0 if request.attempt_index is None else request.attempt_index
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0:
            raise ConfigError(
                "invalid_override",
                "attempt-index must be an integer ≥ 0",
                location="--attempt-index",
            )
        return {(task_values[0], idx)}
    if request.attempt_index is not None:
        raise ConfigError(
            "invalid_override",
            "--attempt-index is only valid with --replace-slot",
            location="--attempt-index",
        )
    return None


def prepare_run_plan(
    request: RunRequest,
    deps: RunDeps,
    *,
    package: str,
    task_values: tuple[str, ...],
    profiles: Path | None,
    fork_request: ForkRequest | None,
) -> ResolvedRunPlan:
    """Validate flags, route Harbor/oracle overrides, and build the suite plan."""
    retain_recovery = resolve_keep_recovery_state(request.keep_recovery_state, env=deps.env)
    overrides = parse_overrides(request.set_overrides)

    chosen_layout = require_layout(request.layout)
    if request.oracle and chosen_layout != LAYOUT_HARBOR:
        raise ConfigError(
            "invalid_override",
            "--oracle is only valid with --layout harbor",
            location="--oracle",
        )
    if request.oracle:
        overrides["/parameters/harbor_oracle"] = True

    k = request.n_attempts if request.n_attempts is not None else 1
    resume_id = (
        request.resume_suite.strip()
        if request.resume_suite and str(request.resume_suite).strip()
        else None
    )
    resume_one = (
        request.resume_attempt.strip()
        if request.resume_attempt and str(request.resume_attempt).strip()
        else None
    )

    if resume_one and resume_id:
        raise ConfigError(
            "invalid_override",
            "--resume cannot be combined with --resume-suite",
            location="--resume",
        )
    if resume_one and len(task_values) != 1:
        raise ConfigError(
            "invalid_override",
            "--resume requires one --task",
            location="--resume",
        )
    if resume_one and k != 1:
        raise ConfigError(
            "invalid_override",
            "--resume runs one Attempt",
            location="--resume",
        )
    if fork_request is not None and (len(task_values) != 1 or k != 1 or request.probe):
        raise ConfigError(
            "fork_requires_one_task",
            "--fork runs one task once and does not probe",
            location="--fork",
        )

    replace_keys = _resolve_replace_keys(
        request,
        task_values=task_values,
        resume_id=resume_id,
    )
    if request.retry_errors and resume_id is None:
        raise ConfigError(
            "suite_retry_errors_requires_resume",
            "retry-errors requires --resume-suite",
            location="--retry-errors",
        )

    plan = deps.suite_runner.plan_suite_run(
        package,
        task_ids=list(task_values),
        max_concurrent_tasks=request.max_concurrent_tasks,
        max_tasks=request.max_tasks,
        n_attempts=k,
        suite_run_id=resume_id,
        layout=chosen_layout,
    )
    return ResolvedRunPlan(
        package=package,
        task_values=task_values,
        profiles=profiles,
        overrides=overrides,
        chosen_layout=chosen_layout,
        retain_recovery=retain_recovery,
        resume_suite_id=resume_id,
        resume_attempt_id=resume_one,
        fork_request=fork_request,
        replace_keys=replace_keys,
        suite_plan=plan,
    )


def suite_final_status(suite_summary: Mapping[str, object]) -> tuple[str, int]:
    """Derive ``ControlStore`` terminal status and process exit code from a suite summary."""
    raw_exit = suite_summary.get("exit_code", 2)
    code = int(raw_exit) if isinstance(raw_exit, int | str) else 2
    if suite_summary.get("cancelled"):
        return "cancelled", code
    return ("completed" if code == 0 else "failed"), code


async def execute_probe(
    request: RunRequest,
    deps: RunDeps,
    *,
    package: str,
    task_values: tuple[str, ...],
    profiles: Path | None,
) -> RunOutcome:
    """Lock and preflight a single task without starting an environment or agent."""
    probe_task = deps.suite_runner.task_for_probe(package, request.layout, list(task_values))
    overrides = parse_overrides(request.set_overrides)
    answer = await deps.probe_attempt(
        package,
        probe_task,
        overrides=overrides or None,
        profiles_path=profiles,
        layout=request.layout,
    )
    return RunOutcome(
        kind="probe",
        exit_code=0 if answer.get("ready") else 2,
        summary=answer,
    )


async def _execute_single_attempt(
    request: RunRequest,
    resolved: ResolvedRunPlan,
    deps: RunDeps,
    hooks: RunHooks,
) -> RunOutcome:
    plan = resolved.suite_plan
    task_id = plan.task_ids[0]
    started = time.monotonic()
    ctx = (
        hooks.open_attempt_progress(task_id)
        if hooks.open_attempt_progress is not None
        else nullcontext((None, None))
    )
    with ctx as (on_phase, on_progress):
        code, result = await deps.run_attempt(
            resolved.package,
            task_id,
            overrides=resolved.overrides or None,
            profiles_path=resolved.profiles,
            keep_workspace=request.keep_workspace,
            keep_recovery_state=resolved.retain_recovery,
            keep_vendor_raw=request.keep_vendor_raw,
            allow_prepare=request.allow_prepare,
            layout=resolved.chosen_layout,
            resume_attempt_id=resolved.resume_attempt_id,
            fork=resolved.fork_request,
            on_phase=on_phase,
            on_progress=on_progress,
        )
    elapsed_ms = (time.monotonic() - started) * 1000.0
    return RunOutcome(
        kind="attempt",
        exit_code=code,
        summary=result.as_dict(),
        task_id=task_id,
        dataset_root=plan.dataset_root,
        dataset_id=plan.dataset_id,
        dataset_version=plan.dataset_version,
        elapsed_ms=elapsed_ms,
    )


async def _execute_suite(
    request: RunRequest,
    resolved: ResolvedRunPlan,
    deps: RunDeps,
    hooks: RunHooks,
) -> RunOutcome:
    plan = resolved.suite_plan
    control_path = deps.control_db_path or (Path.cwd() / ".ageval" / "control.db")
    cs = ControlStore(control_path)
    cs.put(
        plan.suite_run_id,
        status="running",
        owner="cli-run",
        payload={
            "kind": "suite",
            "suite_run_id": plan.suite_run_id,
            "dataset_root": str(plan.dataset_root),
            "pid": os.getpid(),
            "n_attempts": plan.n_attempts,
            "task_ids": list(plan.task_ids),
            "max_concurrent_tasks": plan.max_concurrent_tasks,
            "max_tasks": plan.max_tasks,
        },
    )

    ctx = (
        hooks.open_suite_progress(plan)
        if hooks.open_suite_progress is not None
        else nullcontext(None)
    )
    with ctx as on_progress:
        suite_summary = await deps.suite_runner.execute_suite_run(
            plan,
            overrides=resolved.overrides or None,
            profiles_path=resolved.profiles,
            resume=resolved.resume_suite_id is not None,
            replace_slots=resolved.replace_keys,
            retry_errors=request.retry_errors,
            on_progress=on_progress,
            keep_workspace=request.keep_workspace,
            keep_recovery_state=resolved.retain_recovery,
            keep_vendor_raw=request.keep_vendor_raw,
            allow_prepare=request.allow_prepare,
        )

    final_status, code = suite_final_status(suite_summary)
    cs.put(
        plan.suite_run_id,
        status=final_status,
        owner="cli-run",
        payload={
            "kind": "suite",
            "suite_run_id": plan.suite_run_id,
            "dataset_root": str(plan.dataset_root),
            "exit_code": suite_summary.get("exit_code"),
            "summary_path": suite_summary.get("summary_path"),
            "n_attempts": plan.n_attempts,
            "cancelled": bool(suite_summary.get("cancelled")),
            "max_tasks": plan.max_tasks,
        },
    )
    return RunOutcome(
        kind="suite",
        exit_code=code,
        summary=suite_summary,
        dataset_root=plan.dataset_root,
        dataset_id=plan.dataset_id,
        dataset_version=plan.dataset_version,
    )


async def execute_run(
    request: RunRequest,
    deps: RunDeps,
    *,
    hooks: RunHooks | None = None,
) -> RunOutcome:
    """Execute one ``ageval run`` invocation (probe, single Attempt, or suite)."""
    active_hooks = hooks or RunHooks()
    fork_request = build_fork_request(request)
    if fork_request is None:
        profiles = resolve_agent_binding(
            request.agent,
            request.profiles,
            request.model,
            resolve_agent_specs=deps.resolve_agent_specs,
        )
    else:
        profiles = None

    package = request.package
    if request.install_dir is not None:
        package = str(deps.dataset_checkout(package, dest=request.install_dir))

    task_values = _normalize_task_values(request.tasks)
    deps.suite_runner.validate_task_budget(request.max_tasks, replace_slot=request.replace_slot)

    if fork_request is not None and request.probe:
        raise ConfigError(
            "fork_requires_one_task",
            "--fork runs one task once and does not probe",
            location="--fork",
        )
    if request.probe:
        return await execute_probe(
            request,
            deps,
            package=package,
            task_values=task_values,
            profiles=profiles,
        )

    resolved = prepare_run_plan(
        request,
        deps,
        package=package,
        task_values=task_values,
        profiles=profiles,
        fork_request=fork_request,
    )
    if resolved.is_single_attempt:
        return await _execute_single_attempt(request, resolved, deps, active_hooks)
    return await _execute_suite(request, resolved, deps, active_hooks)
