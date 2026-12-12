"""Public ``ageval run`` use case: mint identity, build the ctx, run the Attempt.

This module assembles one Attempt and maps its outcome to an exit code. It owns
no orchestration: the phase order lives in ``ageval.attempt``.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ageval.application.attempt_runtime import (
    EXIT_ERROR as EXIT_ERROR,
)
from ageval.application.attempt_runtime import (
    EXIT_FAIL as EXIT_FAIL,
)
from ageval.application.attempt_runtime import (
    EXIT_PASS as EXIT_PASS,
)
from ageval.application.attempt_runtime import (
    agent_environment_options,
    bind_evaluate_session_target,
    box_spec,
    environment_options,
    error_fact,
    executor_id,
    exit_code,
    fact_detail,
    http_credentials_missing,
    open_evidence,
    optional_dir,
    selected_profile_id,
    start_agent_service,
    write_result,
)
from ageval.application.phase_timing import timing_from_facts
from ageval.application.recovery import (
    ResumePlan,
    locate_resume,
    open_fresh_activity,
    prune_settled_recovery,
    record_resume,
    refused_plain,
    refused_result,
    seal_recovery_error,
)
from ageval.attempt import run_attempt as run_attempt_pipeline
from ageval.attempt.ctx import AttemptCtx, PhaseObserver
from ageval.attempt.recover import (
    bind_sentinels,
    capture_box,
    classify_environment,
    partial_output,
)
from ageval.config.constants import (
    ENVIRONMENT_DIR,
    EVALUATION_DIR,
    SEED_DIR,
)
from ageval.config.model import LockedTaskConfig, thaw
from ageval.evaluation.bind import AttemptResult, bind_result
from ageval.evidence.store import AGENT_BOX_REL, AttemptEvidenceStore
from ageval.plugins.agent_binding import AgentBinder
from ageval.plugins.binding import bind_winner
from ageval.plugins.bootstrap import ensure_bootstrapped
from ageval.plugins.image_layers import layers_for_graph
from ageval.plugins.protocol import ExtensionGraph
from ageval.plugins.services import ServiceTable
from ageval.plugins.slots import ENVIRONMENT
from ageval.runtime.cancellation import CancellationSignal
from ageval.runtime.identity import IdentityFactory
from ageval.runtime.rpc_transport import AgentServiceServer


@dataclass(frozen=True)
class SuspendedAttempt:
    """Unsealed preempt. Not a PASS, FAIL, or ERROR document."""

    evidence_path: str
    logs: str
    kind: str
    status: str = "suspended"
    score: None = None
    error: None = None
    limit: None = None
    metrics: Mapping[str, Any] | None = None
    preempted: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "score": self.score,
            "error": None,
            "evidence_path": self.evidence_path,
            "logs": self.logs,
            "kind": self.kind,
            "preempted": True,
        }


@dataclass(frozen=True)
class _AttemptPlans:
    replay_plan: Any = None
    replay_source: Path | None = None
    fork_plan: Any = None


@dataclass(frozen=True)
class _EvidenceSetup:
    resumed: ResumePlan
    run_id: str
    trial_id: str
    attempt_id: str
    evidence: AttemptEvidenceStore
    activity: Any


@dataclass(frozen=True)
class _RuntimeBundle:
    registry: Any
    profile_id: str
    services: ServiceTable
    graph: ExtensionGraph
    agent_service: AgentServiceServer
    host: Any


async def probe_attempt(
    dataset: Path | str,
    task: str,
    *,
    profile: str | None = None,
    profiles_path: Path | str | None = None,
    overrides: dict[str, Any] | None = None,
    layout: str = "ageval",
) -> dict[str, object]:
    """Lock and preflight without opening a box or invoking an Agent.

    Answers "would this run here?" — the lock resolves, the winning box says
    whether it could open, and nothing is started either way.
    """
    from ageval.application.composition import build_lock_command

    locked = build_lock_command().lock(
        dataset,
        task,
        profile=profile,
        profiles_path=profiles_path,
        overrides=overrides,
        layout=layout,
    )
    lock = locked.lock
    registry = ensure_bootstrapped()
    binder = AgentBinder(
        profiles=tuple(lock.agent_profiles),
        services=ServiceTable(),
        registry=registry,
        environment=lock.environment,
        environment_options=environment_options(lock),
        requires=thaw(lock.requires),
        task_root=locked.resolved.task_dir,
    )
    graph = binder.graph(selected_profile_id(lock))
    host = bind_winner(
        registry,
        graph,
        ENVIRONMENT,
        spec=box_spec(
            lock,
            task_root=locked.resolved.task_dir,
            attempt_root=Path(tempfile.mkdtemp(prefix="ageval-probe-")),
        ),
        plugin_layers=layers_for_graph(graph),
    )
    probe: dict[str, object] = {
        "task_id": lock.task_id,
        "digest": lock.digest,
        "environment": lock.environment,
        "capabilities": sorted(host.capabilities.names()),
        "started": False,
    }
    try:
        await host.preflight()
    except Exception as exc:  # noqa: BLE001 — the reason is the answer
        probe["ready"] = False
        probe["error"] = f"{type(exc).__name__}: {exc}"
        return probe
    if http_credentials_missing(lock):
        probe["ready"] = False
        probe["error"] = "credential_missing"
        return probe
    probe["ready"] = True
    return probe


async def run_attempt(
    dataset: Path | str,
    task: str,
    *,
    profile: str | None = None,
    profiles_path: Path | str | None = None,
    overrides: dict[str, Any] | None = None,
    keep_workspace: bool = False,
    keep_recovery_state: bool = False,
    keep_vendor_raw: bool = False,
    force_build: bool = False,
    identity_factory: IdentityFactory | None = None,
    on_phase: PhaseObserver | None = None,
    on_progress: Any = None,
    attempt_index: int = 0,
    allow_prepare: bool = False,
    layout: str = "ageval",
    resume_attempt_id: str | None = None,
    suite_run_id: str | None = None,
    recover_unsealed: bool = False,
    resume_recorded_invoke_error: bool = False,
    fork: Any = None,
    replay: Any = None,
) -> tuple[int, AttemptResult | SuspendedAttempt]:
    """Run one foreground Attempt and return its exit code and result."""
    locked, refused = _lock_attempt(
        dataset,
        task,
        profile=profile,
        profiles_path=profiles_path,
        overrides=overrides,
        force_build=force_build,
        allow_prepare=allow_prepare,
        layout=layout,
        on_phase=on_phase,
        fork=fork,
        replay=replay,
        resume_attempt_id=resume_attempt_id,
        recover_unsealed=recover_unsealed,
        suite_run_id=suite_run_id,
    )
    if refused is not None:
        return refused

    lock = locked.lock
    dataset_root = locked.resolved.dataset_root
    task_root = locked.resolved.task_dir
    plans, refused = _resolve_attempt_plans(
        dataset_root,
        lock=lock,
        lock_summary=locked.summary(),
        fork=fork,
        replay=replay,
    )
    if refused is not None:
        return refused

    setup = _prepare_evidence_and_activity(
        dataset_root,
        lock=lock,
        lock_summary=locked.summary(),
        attempt_index=attempt_index,
        identity_factory=identity_factory,
        resume_attempt_id=resume_attempt_id,
        suite_run_id=suite_run_id,
        recover_unsealed=recover_unsealed,
        resume_recorded_invoke_error=resume_recorded_invoke_error,
        fork_plan=plans.fork_plan,
    )
    if isinstance(setup, tuple):
        return setup

    runtime = await _assemble_runtime(
        lock=lock,
        task_root=task_root,
        attempt_id=setup.attempt_id,
        evidence=setup.evidence,
        on_phase=on_phase,
    )
    ctx, refused = await _build_and_wire_context(
        lock=lock,
        dataset_root=dataset_root,
        task_root=task_root,
        setup=setup,
        runtime=runtime,
        plans=plans,
        replay=replay,
        keep_workspace=keep_workspace,
        keep_vendor_raw=keep_vendor_raw,
        on_phase=on_phase,
        on_progress=on_progress,
        attempt_index=attempt_index,
        suite_run_id=suite_run_id,
    )
    if refused is not None:
        return refused

    # Archive any prior settled verdict before continuing, so the re-seal writes
    # a fresh result.json while the earlier settlement stays readable.
    resume_doc = record_resume(setup.evidence, setup.activity, setup.resumed, locked.summary())
    try:
        await run_attempt_pipeline(ctx)
    finally:
        # The run phase stops it too; this is the guarantee for earlier failures.
        runtime.agent_service.stop()

    if ctx.suspended:
        # Same Attempt, no result.json. Resume attaches through the activity header.
        return 0, SuspendedAttempt(
            evidence_path=setup.evidence.locator,
            logs=setup.evidence.locator,
            kind=str(runtime.host.kind),
        )

    return _settle_attempt(
        ctx=ctx,
        setup=setup,
        runtime=runtime,
        plans=plans,
        dataset_root=dataset_root,
        lock_summary=locked.summary(),
        resume_doc=resume_doc,
        resume_attempt_id=resume_attempt_id,
        keep_workspace=keep_workspace,
        keep_recovery_state=keep_recovery_state,
    )


def _lock_attempt(
    dataset: Path | str,
    task: str,
    *,
    profile: str | None,
    profiles_path: Path | str | None,
    overrides: dict[str, Any] | None,
    force_build: bool,
    allow_prepare: bool,
    layout: str,
    on_phase: PhaseObserver | None,
    fork: Any,
    replay: Any,
    resume_attempt_id: str | None,
    recover_unsealed: bool,
    suite_run_id: str | None,
) -> tuple[Any, tuple[int, AttemptResult] | None]:
    from ageval.application.composition import build_lock_command
    from ageval.application.fork import (
        ForkRejection,
        model_override,
        solver_role_from_source,
        source_profiles_file,
    )
    from ageval.config.errors import ConfigError

    if fork is not None and (resume_attempt_id or recover_unsealed or suite_run_id):
        return None, refused_plain(
            kind="",
            evidence_path="",
            title="fork_resume_exclusive",
            message="--fork cannot be combined with --resume",
        )
    fork_overrides = dict(overrides or {})
    if fork is not None:
        try:
            role = solver_role_from_source(
                Path(dataset),
                fork.source_attempt_id,
                fork.checkpoint_seq,
            )
        except ForkRejection as exc:
            return None, refused_plain(
                kind="",
                evidence_path="",
                title=exc.error_code,
                message=exc.message,
            )
        fork_overrides.update(model_override(role, fork.model))
        profiles_path = source_profiles_file(Path(dataset), fork.source_attempt_id)

    # Lock and preflight run before AttemptCtx exists; notify the observer
    # directly so the live label covers the whole Attempt, not just the phases.
    if on_phase is not None:
        on_phase("started", "lock")
    mcp_overrides = getattr(replay, "mcp_overrides", None) if replay is not None else None
    try:
        locked = build_lock_command().lock(
            dataset,
            task,
            profile=profile,
            profiles_path=profiles_path,
            overrides=fork_overrides or None,
            mcp_overrides=mcp_overrides,
            force_build=force_build,
            allow_prepare=allow_prepare,
            layout=layout,
        )
    except ConfigError as exc:
        if replay is not None:
            return None, refused_plain(
                kind="",
                evidence_path="",
                title=exc.error_code,
                message=exc.message,
            )
        raise
    finally:
        if fork is not None and profiles_path is not None:
            Path(profiles_path).unlink(missing_ok=True)
    if on_phase is not None:
        on_phase("finished", "lock")
    return locked, None


def _resolve_attempt_plans(
    dataset_root: Path,
    *,
    lock: LockedTaskConfig,
    lock_summary: Mapping[str, object],
    fork: Any,
    replay: Any,
) -> tuple[_AttemptPlans, tuple[int, AttemptResult] | None]:
    replay_plan = None
    replay_source: Path | None = None
    if replay is not None:
        from ageval.application.replay import (
            ReplayRejection,
            load_replay_plan,
            source_attempt_dir,
        )

        try:
            replay_source = source_attempt_dir(dataset_root, replay.source_attempt_id)
            replay_plan = load_replay_plan(
                dataset_root,
                replay,
                lock_summary=lock_summary,
                registry=ensure_bootstrapped(),
                executor_id=executor_id(lock, selected_profile_id(lock)),
            )
        except ReplayRejection as exc:
            return _AttemptPlans(), refused_plain(
                kind=str(lock.environment),
                evidence_path="",
                title=exc.error_code,
                message=exc.message,
            )
    fork_plan = None
    if fork is not None:
        from ageval.application.fork import ForkRejection, prepare_fork

        try:
            fork_plan = prepare_fork(dataset_root, fork, child_lock=dict(lock_summary))
        except ForkRejection as exc:
            return _AttemptPlans(), refused_plain(
                kind=str(lock.environment),
                evidence_path="",
                title=exc.error_code,
                message=exc.message,
            )
    return _AttemptPlans(
        replay_plan=replay_plan,
        replay_source=replay_source,
        fork_plan=fork_plan,
    ), None


def _prepare_evidence_and_activity(
    dataset_root: Path,
    *,
    lock: LockedTaskConfig,
    lock_summary: Mapping[str, object],
    attempt_index: int,
    identity_factory: IdentityFactory | None,
    resume_attempt_id: str | None,
    suite_run_id: str | None,
    recover_unsealed: bool,
    resume_recorded_invoke_error: bool,
    fork_plan: Any,
) -> _EvidenceSetup | tuple[int, AttemptResult]:
    resumed = locate_resume(
        dataset_root,
        lock_digest=lock.digest,
        task_id=lock.task_id,
        attempt_index=attempt_index,
        resume_attempt_id=resume_attempt_id,
        suite_run_id=suite_run_id,
        recover_unsealed=recover_unsealed,
        resume_recorded_invoke_error=resume_recorded_invoke_error,
    )
    if resumed.refused is not None:
        return resumed.refused

    run_id, trial_id, attempt_id = _resolve_attempt_identity(
        resumed,
        lock_digest=lock.digest,
        identity_factory=identity_factory,
    )
    evidence = open_evidence(
        dataset_root=dataset_root,
        lock=lock,
        run_id=run_id,
        attempt_id=attempt_id,
    )
    if resumed.activity is not None:
        evidence.sync_invocation_counters()
    else:
        evidence.write_lock_summary(dict(lock_summary))

    if fork_plan is not None:
        from ageval.application.fork import copy_fork_prefix

        activity = copy_fork_prefix(
            fork_plan.source_dir,
            evidence.root,
            seq=fork_plan.checkpoint_seq,
            run_id=run_id,
            trial_id=trial_id,
            attempt_id=attempt_id,
            digest=lock.digest,
        )
    else:
        activity = resumed.activity or open_fresh_activity(
            evidence,
            lock=lock,
            run_id=run_id,
            trial_id=trial_id,
            attempt_id=attempt_id,
            attempt_index=attempt_index,
            suite_run_id=suite_run_id,
        )
    if resumed.activity is not None:
        bind_sentinels(activity, evidence.sentinels)
    if activity.corrupt:
        resume_doc = record_resume(evidence, activity, resumed, lock_summary)
        return seal_recovery_error(
            evidence,
            kind=str(lock.environment),
            phase="run",
            title="activity_log_corrupt",
            message=activity.corrupt,
            resume=resume_doc,
        )
    return _EvidenceSetup(
        resumed=resumed,
        run_id=run_id,
        trial_id=trial_id,
        attempt_id=attempt_id,
        evidence=evidence,
        activity=activity,
    )


async def _assemble_runtime(
    *,
    lock: LockedTaskConfig,
    task_root: Path,
    attempt_id: str,
    evidence: AttemptEvidenceStore,
    on_phase: PhaseObserver | None,
) -> _RuntimeBundle:
    registry = ensure_bootstrapped()
    profile_id = selected_profile_id(lock)
    services = ServiceTable()
    binder = AgentBinder(
        profiles=tuple(lock.agent_profiles),
        services=services,
        registry=registry,
        environment=lock.environment,
        environment_options=environment_options(lock),
        requires=thaw(lock.requires),
        task_root=task_root,
    )
    graph = binder.graph(profile_id)
    # The service comes up first so the box can carry its socket in.
    # Each phase arms its own clock; nothing is charged before environment.
    agent_service = start_agent_service(
        attempt_id=attempt_id,
        binder=binder,
        lock=lock,
        evidence=evidence,
    )
    host = bind_winner(
        registry,
        graph,
        ENVIRONMENT,
        spec=box_spec(
            lock,
            task_root=task_root,
            attempt_root=evidence.path(AGENT_BOX_REL),
        ),
        plugin_layers=layers_for_graph(graph),
        options=agent_environment_options(lock, graph),
    )
    services.register(ENVIRONMENT, host, plugin_id=graph.winners[ENVIRONMENT].plugin_id)
    if on_phase is not None:
        on_phase("started", "preflight")
    await host.preflight()
    if on_phase is not None:
        on_phase("finished", "preflight")
    return _RuntimeBundle(
        registry=registry,
        profile_id=profile_id,
        services=services,
        graph=graph,
        agent_service=agent_service,
        host=host,
    )


async def _build_and_wire_context(
    *,
    lock: LockedTaskConfig,
    dataset_root: Path,
    task_root: Path,
    setup: _EvidenceSetup,
    runtime: _RuntimeBundle,
    plans: _AttemptPlans,
    replay: Any,
    keep_workspace: bool,
    keep_vendor_raw: bool,
    on_phase: PhaseObserver | None,
    on_progress: Any,
    attempt_index: int,
    suite_run_id: str | None,
) -> tuple[AttemptCtx, tuple[int, AttemptResult] | None]:
    ctx = AttemptCtx(
        run_id=setup.run_id,
        trial_id=setup.trial_id,
        attempt_id=setup.attempt_id,
        lock=lock,
        profile_id=runtime.profile_id,
        bindings=runtime.graph,
        registry=runtime.registry,
        services=runtime.services,
        host=runtime.host,
        evidence=setup.evidence,
        cancellation=CancellationSignal(),
        task_root=task_root,
        dataset_root=dataset_root,
        seed_dir=optional_dir(task_root, lock, "seed_dir", SEED_DIR),
        environment_src=optional_dir(task_root, lock, "environment_dir", ENVIRONMENT_DIR),
        evaluation_src=optional_dir(task_root, lock, "evaluation_dir", EVALUATION_DIR),
        agent_service=runtime.agent_service,
        keep_workspace=keep_workspace,
        keep_vendor_raw=keep_vendor_raw,
        on_phase=on_phase,
        activity=setup.activity,
        fork_checkpoint_seq=None if plans.fork_plan is None else plans.fork_plan.checkpoint_seq,
        fork_provenance=None
        if plans.fork_plan is None
        else plans.fork_plan.provenance(child_digest=lock.digest, verified=True),
        replay_plan=plans.replay_plan,
        replay_source_id="" if replay is None else str(replay.source_attempt_id),
        replay_source_dir=plans.replay_source,
        replay_evaluate=bool(getattr(replay, "evaluate", False)),
        replay_comparator=getattr(replay, "comparator", None) if replay is not None else None,
        replay_overrides=_replay_overrides_summary(replay, lock) if replay is not None else None,
        suite_run_id=suite_run_id,
    )
    bind_evaluate_session_target(ctx, runtime.agent_service)
    parent = runtime.agent_service.service
    parent.activity = setup.activity
    parent.elapsed_ms_provider = ctx.active_elapsed_ms
    parent.checkpoint_capture = lambda seq: capture_box(ctx, seq)
    parent.read_partial = lambda: partial_output(ctx)
    if (
        plans.fork_plan is None
        and parent.invoke_quota is not None
        and setup.resumed.activity is not None
    ):
        parent.invoke_quota.restore_used(setup.activity.admitted_run_invoke_count())
    if plans.fork_plan is None and setup.resumed.activity is not None:
        decision = await classify_environment(ctx)
        parent.environment_reattached = bool(ctx.recovery_attached)
        if decision == "busy":
            runtime.agent_service.stop()
            return ctx, refused_result(
                setup.evidence,
                kind=str(lock.environment),
                title="attempt_still_busy",
                message="the environment is still running this Attempt",
            )
    if suite_run_id:
        from ageval.runtime.preempt import preempt_blocks_task

        parent.preempt_requested = lambda: preempt_blocks_task(
            dataset_root, suite_run_id, lock.task_id
        )
    parent.on_limit_reached = ctx.note_limit_reached
    parent.on_phase_clock = lambda frozen: (
        ctx.freeze_phase_clock() if frozen else ctx.thaw_phase_clock()
    )
    parent.record_stall_fact = ctx.record_fact
    parent.on_phase = on_phase
    parent.on_progress = on_progress
    parent.task_id = lock.task_id
    parent.attempt_index = attempt_index
    return ctx, None


def _settle_attempt(
    *,
    ctx: AttemptCtx,
    setup: _EvidenceSetup,
    runtime: _RuntimeBundle,
    plans: _AttemptPlans,
    dataset_root: Path,
    lock_summary: Mapping[str, object],
    resume_doc: Mapping[str, object] | None,
    resume_attempt_id: str | None,
    keep_workspace: bool,
    keep_recovery_state: bool,
) -> tuple[int, AttemptResult]:
    fork_doc = ctx.fork_provenance if isinstance(ctx.fork_provenance, dict) else None
    replay_doc = ctx.replay_provenance if isinstance(ctx.replay_provenance, dict) else None
    if replay_doc is not None:
        replay_doc["evaluated"] = ctx.evaluation_result is not None
    unevaluated = (
        plans.replay_plan is not None
        and not ctx.replay_evaluate
        and ctx.evaluation_result is None
        and error_fact(ctx) is None
    )
    result = bind_result(
        evaluator_raw=ctx.evaluation_result,
        kind=runtime.host.kind,
        capabilities_used=sorted(runtime.host.capabilities.names()),
        agent_invocations=len(setup.evidence.list_invocations()),
        evidence_path=setup.evidence.locator,
        cleanup_warning=fact_detail(ctx, "cleanup_warning", "error"),
        error=error_fact(ctx),
        limit=fact_detail(ctx, "limit_reached", "name"),
        facts=tuple(ctx.facts_as_list()),
        fork=fork_doc,
        replay=replay_doc,
        resume=resume_doc,
        unevaluated=unevaluated,
    )
    facts = ctx.facts_as_list()
    summary: dict[str, object] = {
        "result": result.as_dict(),
        "facts": facts,
        "phase_timing": timing_from_facts(facts),
        "keep_vendor_raw": ctx.keep_vendor_raw,
    }
    extra = ctx.summary_extra
    if extra:
        summary["extra"] = extra
    if fork_doc:
        summary["fork"] = fork_doc
    if replay_doc:
        summary["replay"] = replay_doc
    setup.evidence.write_summary(summary)
    write_result(setup.evidence, result)
    _persist_replay_input(setup.evidence.root, setup.activity, lock_summary, runtime.graph)
    prune_settled_recovery(
        setup.evidence.root,
        keep_workspace=keep_workspace,
        keep_recovery_state=keep_recovery_state,
    )
    if resume_doc is not None and resume_attempt_id:
        from ageval.application.suite.refresh import refresh_suite_slots

        refresh_suite_slots(dataset_root, setup.attempt_id)
    return exit_code(result), result


def _resolve_attempt_identity(
    resumed: ResumePlan,
    *,
    lock_digest: str,
    identity_factory: IdentityFactory | None,
) -> tuple[str, str, str]:
    """Return ``(run_id, trial_id, attempt_id)`` from resumed header or a fresh mint."""
    if resumed.header is not None:
        payload = resumed.header.payload
        return (
            str(payload["run_id"]),
            str(payload["trial_id"]),
            str(payload["attempt_id"]),
        )
    if resumed.attempt_id:
        return resumed.attempt_id, resumed.attempt_id, resumed.attempt_id
    factory = identity_factory or IdentityFactory()
    run_ident = factory.new_run()
    trial_ident = factory.new_trial(run_ident, lock_digest)
    attempt_ident = factory.new_attempt(trial_ident)
    return run_ident.value, trial_ident.value, attempt_ident.value


def _replay_overrides_summary(replay: Any, lock: LockedTaskConfig) -> dict[str, object] | None:
    """Secret-free summary of explicit diagnostic overrides applied to a replay."""
    out: dict[str, object] = {}
    profiles_path = getattr(replay, "profiles_path", None)
    if profiles_path is not None:
        out["profiles"] = Path(profiles_path).name
        out["environment"] = str(lock.environment)
        overlay = thaw(lock.job_overlay) if lock.job_overlay else {}
        env_opts = overlay.get("environment_options") if isinstance(overlay, dict) else {}
        if isinstance(env_opts, dict):
            image = env_opts.get("image") or env_opts.get("docker_image")
            if isinstance(image, str) and image.strip():
                out["image"] = image.strip()
    mcp_overrides = getattr(replay, "mcp_overrides", None)
    if isinstance(mcp_overrides, Mapping) and mcp_overrides:
        out["mcp_overrides"] = {
            str(name): dict(patch) if isinstance(patch, Mapping) else {}
            for name, patch in sorted(mcp_overrides.items())
        }
    return out or None


def _persist_replay_input(
    attempt_dir: Path, activity: Any, lock_doc: Mapping[str, object], graph: Any
) -> None:
    """Write the replay input next to activity. Prune deletes both together."""
    from ageval.evidence.replay_input import (
        build_replay_input,
        identities_from_lock,
        write_replay_input,
    )
    from ageval.plugins.base import BaseExecutor
    from ageval.plugins.slots import EXECUTOR

    records = getattr(activity, "records", None)
    if not isinstance(records, list):
        return
    winner = graph.winners.get(EXECUTOR) if graph is not None else None
    impl = getattr(winner, "impl", None) or BaseExecutor
    classify = getattr(impl, "classify_replay_actions", BaseExecutor.classify_replay_actions)
    raw_mcp = lock_doc.get("mcp_servers")
    mcp_servers = (
        [item for item in raw_mcp if isinstance(item, Mapping)]
        if isinstance(raw_mcp, list | tuple)
        else None
    )
    write_replay_input(
        attempt_dir,
        build_replay_input(
            records,
            identities_from_lock(lock_doc),
            classify,
            mcp_servers=mcp_servers,
        ),
    )
