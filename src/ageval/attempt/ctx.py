"""AttemptCtx — the only object phases and plugins share.

The field list is deliberately closed. A phase or plugin that needs something
new must get it here explicitly, so "what can a plugin touch" stays readable.
PASS enters exactly once, through ``bind_evaluation``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ageval.config.model import LockedTaskConfig, thaw
from ageval.environments.protocol import EnvironmentProvider
from ageval.plugins.protocol import ExtensionGraph
from ageval.plugins.registry import ExtensionRegistry
from ageval.plugins.services import ServiceTable
from ageval.runtime.cancellation import CancellationSignal


class EvaluationBindingError(RuntimeError):
    """Raised when something other than the evaluate phase tries to set the verdict."""


PhaseObserver = Callable[[str, str], None]
"""Live phase observer: called with (``"started"`` | ``"finished"``, phase name).

Observational only — phases never read it, and it never changes the sequence."""


@dataclass
class PhaseFact:
    """One recorded fact from a phase or a chain handler."""

    phase: str
    name: str
    detail: dict[str, Any]


@dataclass
class AttemptCtx:
    """Everything one Attempt needs; nothing more."""

    run_id: str
    trial_id: str
    attempt_id: str
    lock: LockedTaskConfig
    profile_id: str
    bindings: ExtensionGraph
    registry: ExtensionRegistry
    services: ServiceTable
    host: EnvironmentProvider
    evidence: Any
    cancellation: CancellationSignal
    # Engine-owned locations: the member task directory and its dataset root.
    task_root: Path
    dataset_root: Path
    # Isolated evaluate: a second EnvironmentProvider instance. None = same box.
    evaluate_host: EnvironmentProvider | None = None
    # Named scoring hosts (evaluation.environments). Bound at composition; started lazily.
    evaluate_hosts: dict[str, EnvironmentProvider] = field(default_factory=dict)
    # Boxes that exist and must be reclaimed by cleanup, even if unusable.
    started_evaluate_names: set[str] = field(default_factory=set)
    # Boxes whose restriction and materialization both succeeded. Only these may
    # be handed back to a caller; a started-but-unready box must stay refused.
    ready_evaluate_names: set[str] = field(default_factory=set)
    # Host-side upload sources. Phases never read the rest of the task tree.
    seed_dir: Path | None = None
    environment_src: Path | None = None
    evaluation_src: Path | None = None
    agent_service: Any = None
    # Environment-scoped MCP runtime & proxy (started in environment, sealed before harvest).
    mcp_runtime: Any = None
    deadline_monotonic: float | None = None
    keep_workspace: bool = False
    keep_vendor_raw: bool = False
    # Regrade replays verifier-collect bytes and does not run collect commands.
    regrade: bool = False
    summary_extra: dict[str, Any] | None = None
    on_phase: PhaseObserver | None = None
    phase_facts: list[PhaseFact] = field(default_factory=list)
    # Absolute ACP argv0 resolved in the box, keyed by entry id. Not a lock field.
    acp_entry_argv0: dict[str, str] = field(default_factory=dict)
    phase: str = "created"
    evaluation_result: Any = None
    activity: Any = None
    checkpoints: Any = None
    recovery_attached: bool = False
    recovery_rebuild: bool = False
    # Selected parent cut restored onto this Attempt's fresh box. Not an attach.
    fork_checkpoint_seq: int | None = None
    fork_provenance: Any = None
    # Diagnosed terminal-action or MCP replay program. None means a normal solver run.
    replay_plan: Any = None
    replay_source_id: str = ""
    replay_source_dir: Any = None
    replay_evaluate: bool = False
    replay_comparator: Any = None
    replay_overrides: Any = None
    replay_provenance: Any = None
    # Suite job this Attempt belongs to. Preempt reads that job's request file.
    suite_run_id: str | None = None
    # Cooperative preempt finished the run phase without a verdict or result.json.
    suspended: bool = False
    _budget_seconds: float | None = None
    _spent_offset: float = 0.0
    _writers_stopped: bool = False
    _phase_clock_frozen: bool = False
    _frozen_remaining: float | None = None
    _clock_holds: int = 0
    _clock_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # --- verdict -------------------------------------------------------------

    def bind_evaluation(self, result: Any) -> None:
        """Bind the independent evaluator's result. The only source of PASS."""
        if self.phase != "evaluate":
            raise EvaluationBindingError(
                f"evaluation may only be bound from the evaluate phase (in {self.phase!r})"
            )
        if self.evaluation_result is not None:
            raise EvaluationBindingError("evaluation already bound for this Attempt")
        if not isinstance(result, dict):
            raise EvaluationBindingError("evaluator must return a dict")
        self.evaluation_result = result

    # --- budget --------------------------------------------------------------

    def arm_phase_budget(self, key: str) -> None:
        """Start this phase's clock from ``limits.<key>``.

        A missing lock leaves any caller-supplied deadline alone. A non-positive
        value leaves the phase unbounded. The parent Agent Service reads the
        same instant for invoke and session refusals.
        """
        lock = self.lock
        if lock is None:
            return
        limits = thaw(getattr(lock, "limits", None) or {})
        raw = limits.get(key) if isinstance(limits, dict) else None
        already_ms = 0.0
        if self.activity is not None:
            phase_name = {
                "environment_seconds": "environment",
                "wall_time_seconds": "run",
                "evaluate_seconds": "evaluate",
            }.get(key, "")
            if phase_name:
                already_ms = float(self.activity.phase_elapsed_ms(phase_name))
        self._spent_offset = max(0.0, already_ms) / 1000.0
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            self._budget_seconds = None
            self.deadline_monotonic = None
        else:
            self._budget_seconds = float(raw)
            remaining = self._budget_seconds - self._spent_offset
            if remaining <= 0:
                self.deadline_monotonic = time.monotonic()
            else:
                self.deadline_monotonic = time.monotonic() + remaining
        self._push_agent_deadline()

    def active_elapsed_ms(self) -> float:
        """Active milliseconds already consumed on the current phase clock."""
        if self._budget_seconds is None:
            return self._spent_offset * 1000.0
        remaining = self.remaining_seconds()
        if remaining is None:
            return self._spent_offset * 1000.0
        return max(0.0, (self._budget_seconds - remaining) * 1000.0)

    def freeze_phase_clock(self) -> None:
        """Hold the current phase's remaining time while an upstream stall waits.

        ``remaining_seconds`` stays at the snapshot taken here. The task worker
        and the eval worker re-read that snapshot, so the original deadline does
        not kill them during the stall.
        """
        with self._clock_lock:
            self._clock_holds += 1
            if self._phase_clock_frozen:
                return
            self._frozen_remaining = self.remaining_seconds()
            self._phase_clock_frozen = True

    def thaw_phase_clock(self) -> None:
        """Resume the phase clock from the snapshot ``freeze_phase_clock`` took.

        A second open stall keeps the snapshot. The deadline moves only when
        the last stall releases it.
        """
        with self._clock_lock:
            if self._clock_holds > 0:
                self._clock_holds -= 1
            if self._clock_holds != 0 or not self._phase_clock_frozen:
                return
            remaining = self._frozen_remaining
            self._phase_clock_frozen = False
            self._frozen_remaining = None
            if remaining is None:
                self.deadline_monotonic = None
            else:
                self.deadline_monotonic = time.monotonic() + remaining
        self._push_agent_deadline()

    def _push_agent_deadline(self) -> None:
        service = self.agent_service
        if service is None:
            return
        parent = getattr(service, "service", None) or service
        if hasattr(parent, "deadline_monotonic"):
            parent.deadline_monotonic = self.deadline_monotonic

    def remaining_seconds(self) -> float | None:
        """Seconds left on the current phase clock, or None when unbounded.

        While the clock is frozen, this is the snapshot from ``freeze_phase_clock``
        and does not decrease.
        """
        if self._phase_clock_frozen:
            return self._frozen_remaining
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def phase_budget_exhausted(self) -> bool:
        remaining = self.remaining_seconds()
        return remaining is not None and remaining <= 0.0

    def assert_deadline(self) -> None:
        """Fail this phase when its clock is already out.

        Run does not use this: a run-phase limit is recorded and then scored.
        """
        if not self.phase_budget_exhausted():
            return
        token = {
            "environment": "environment_timeout",
            "evaluate": "evaluate_timeout",
        }.get(self.phase, "phase_budget_exceeded")
        raise TimeoutError(token)

    def note_limit_reached(self, name: str) -> None:
        """Record the first run-phase limit. Later hits do not replace it."""
        if self.limit_name() is not None:
            return
        self.record_fact("limit_reached", {"name": name})

    def limit_name(self) -> str | None:
        for fact in self.phase_facts:
            if fact.name != "limit_reached":
                continue
            value = fact.detail.get("name")
            if isinstance(value, str) and value:
                return value
        return None

    # --- writers -------------------------------------------------------------

    def mark_writers_stopped(self) -> None:
        self._writers_stopped = True

    def assert_writers_stopped(self) -> None:
        """Evaluate must not start while run-phase Agent writers can still write."""
        if not self._writers_stopped:
            raise RuntimeError("agent writers not confirmed stopped before evaluate")

    @property
    def scoring_host(self) -> EnvironmentProvider:
        """Singular scoring box. Named maps use ``evaluate_hosts`` instead."""
        return self.evaluate_host if self.evaluate_host is not None else self.host

    async def ensure_named_host(self, name: str) -> EnvironmentProvider:
        """Lazily start one named scoring host (used by runtime eval worker)."""
        from ageval.attempt.phases.evaluate import ensure_named_host as _ensure

        return await _ensure(self, name)

    # --- facts ---------------------------------------------------------------

    def record_fact(self, name: str, detail: dict[str, Any] | None = None) -> None:
        self.phase_facts.append(PhaseFact(phase=self.phase, name=name, detail=dict(detail or {})))

    def facts_as_list(self) -> list[dict[str, Any]]:
        return [
            {"phase": f.phase, "name": f.name, **({"detail": f.detail} if f.detail else {})}
            for f in self.phase_facts
        ]
