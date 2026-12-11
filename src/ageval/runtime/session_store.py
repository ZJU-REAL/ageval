"""Session/binding registry and lifecycle for ParentAgentService.

Tracks open logical sessions, ordinal session IDs, run-phase sealing,
evaluate-phase named environment targeting, open/close chain hooks,
invocation handles, and executor concurrency compatibility.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ageval.evidence.store import InvocationHandle
from ageval.runtime.agent_binding import AgentBinderProtocol, UnknownProfileError
from ageval.runtime.chains import ChainGraph
from ageval.runtime.rpc_transport import RpcPayload
from ageval.runtime.slots import (
    AFTER_AGENT_CLOSE,
    AFTER_AGENT_OPEN,
    BEFORE_AGENT_CLOSE,
    BEFORE_AGENT_OPEN,
)

# Parent-egress judges: environment= does not attach. In-box exec (oneshot / dsh)
# still targets the named scoring host.
PARENT_EGRESS_EXECUTORS = frozenset({"openai-http", "anthropic-http"})

ChainRunner = Callable[["SessionBinding", str, Any], Any]
CloseFailureRecorder = Callable[[str, str, BaseException], None]


@dataclass
class SessionBinding:
    """One open logical session: a bound executor and its locked graph."""

    session_id: str
    attempt_id: str
    profile_id: str
    model: str
    executor_kind: str
    executor: Any
    graph: ChainGraph
    actor_id: str | None = None
    closed: bool = False
    last_handle: InvocationHandle | None = None
    handles: dict[str, InvocationHandle] = field(default_factory=dict)


class SessionStore:
    """Thread-safe registry of logical agent sessions for one Attempt."""

    def __init__(
        self,
        *,
        attempt_id: str,
        binder: AgentBinderProtocol,
        lock: threading.RLock | None = None,
    ) -> None:
        self.attempt_id = attempt_id
        self.binder = binder
        self._lock = lock if lock is not None else threading.RLock()
        self._sessions: dict[str, SessionBinding] = {}
        self._ordinals: dict[tuple[str, str, str], int] = {}
        self._run_sealed = False
        self._run_profile_ids: set[str] = set()

    @property
    def run_sealed(self) -> bool:
        with self._lock:
            return self._run_sealed

    @run_sealed.setter
    def run_sealed(self, value: bool) -> None:
        with self._lock:
            self._run_sealed = bool(value)

    @property
    def run_profile_ids(self) -> set[str]:
        return self._run_profile_ids

    def get(self, session_id: str) -> SessionBinding | None:
        with self._lock:
            return self._sessions.get(session_id)

    def session_graph(self, session_id: str) -> ChainGraph | None:
        """The graph pinned to an open session (evidence / inspection)."""
        binding = self.get(session_id)
        return None if binding is None else binding.graph

    def open_session_ids(self) -> list[str]:
        with self._lock:
            return [sid for sid, binding in self._sessions.items() if not binding.closed]

    def seal_run_profiles(self) -> list[str]:
        """Seal run-phase profiles and return currently open session IDs."""
        with self._lock:
            self._run_sealed = True
            self._run_profile_ids = {binding.profile_id for binding in self._sessions.values()}
            return [sid for sid, binding in self._sessions.items() if not binding.closed]

    def seal_profile_ids(self, profile_ids: Iterable[str]) -> None:
        """Seal profiles that never opened a session (e.g. regrade skips run)."""
        ids = {str(profile_id).strip() for profile_id in profile_ids if str(profile_id).strip()}
        with self._lock:
            self._run_sealed = True
            self._run_profile_ids.update(ids)

    def open_session(
        self,
        *,
        profile_id: str,
        actor_id: str | None = None,
        environment: str | None = None,
        evaluate_environment_names: frozenset[str] | None = None,
        evaluate_environment_binder: Any = None,
        drive_async: Callable[[Any], Any],
        run_chain: ChainRunner,
        on_session_created: Callable[[SessionBinding, str | None], None] | None = None,
    ) -> RpcPayload:
        """Bind a profile, register the session, and execute open lifecycle chains."""
        with self._lock:
            if self._run_sealed and profile_id in self._run_profile_ids:
                return {
                    "ok": False,
                    "error": "solver_writers_stopped",
                    "profile_id": profile_id,
                }
        actor = str(actor_id).strip() if actor_id and str(actor_id).strip() else None
        targeted = self.target_evaluate_environment(
            profile_id,
            environment,
            evaluate_environment_names=evaluate_environment_names,
            evaluate_environment_binder=evaluate_environment_binder,
            drive_async=drive_async,
        )
        if targeted is not None:
            return targeted
        try:
            bound = self.binder.bind(profile_id)
        except UnknownProfileError:
            return {"ok": False, "error": "unknown_profile", "profile_id": profile_id}
        except Exception as exc:  # noqa: BLE001 — binding fails closed, once
            kind = getattr(exc, "kind", None) or type(exc).__name__
            return {
                "ok": False,
                "error": str(kind),
                "profile_id": profile_id,
                "detail": str(exc),
            }

        session_id = self._next_session_id(profile_id, actor, environment)
        binding = SessionBinding(
            session_id=session_id,
            attempt_id=self.attempt_id,
            profile_id=profile_id,
            model=bound.model,
            executor_kind=bound.plugin_id,
            executor=bound.executor,
            graph=bound.graph,
            actor_id=actor,
        )
        if on_session_created is not None:
            on_session_created(binding, environment)
        with self._lock:
            self._sessions[binding.session_id] = binding

        meta: dict[str, object] = {
            "session_id": binding.session_id,
            "profile_id": profile_id,
            "executor_plugin": binding.executor_kind,
            "actor_id": actor,
        }
        try:
            run_chain(binding, BEFORE_AGENT_OPEN, meta)
            run_chain(binding, AFTER_AGENT_OPEN, meta)
        except Exception as exc:  # noqa: BLE001 — no half-open session
            with self._lock:
                self._sessions.pop(binding.session_id, None)
            kind = getattr(exc, "kind", None) or type(exc).__name__
            return {
                "ok": False,
                "error": "agent_open_hook_failed",
                "profile_id": profile_id,
                "detail": f"{kind}: {exc}",
            }
        return {
            "ok": True,
            "session_id": binding.session_id,
            "profile_id": profile_id,
            "actor_id": actor,
            "attempt_id": self.attempt_id,
            "provider_session_handle": None,
            "executor_plugin": binding.executor_kind,
        }

    def target_evaluate_environment(
        self,
        profile_id: str,
        environment: str | None,
        *,
        evaluate_environment_names: frozenset[str] | None,
        evaluate_environment_binder: Any,
        drive_async: Callable[[Any], Any],
    ) -> RpcPayload | None:
        """Bind ACP attach to a named scoring host. HTTP judges ignore the name."""
        name = str(environment).strip() if environment else ""
        names = evaluate_environment_names
        sealed = self.run_sealed
        if not name:
            if not names or not sealed:
                return None
            try:
                omitted = self.binder.profile(profile_id)
            except UnknownProfileError:
                return {"ok": False, "error": "unknown_profile", "profile_id": profile_id}
            if str(omitted.get("executor") or "") in PARENT_EGRESS_EXECUTORS:
                return None
            return {
                "ok": False,
                "error": "unknown_evaluate_environment",
                "profile_id": profile_id,
            }
        if names is None or name not in names:
            return {
                "ok": False,
                "error": "unknown_evaluate_environment",
                "profile_id": profile_id,
            }
        try:
            row = self.binder.profile(profile_id)
        except UnknownProfileError:
            return {"ok": False, "error": "unknown_profile", "profile_id": profile_id}
        if str(row.get("executor") or "") in PARENT_EGRESS_EXECUTORS:
            return None
        if not sealed or evaluate_environment_binder is None:
            return {
                "ok": False,
                "error": "unknown_evaluate_environment",
                "profile_id": profile_id,
            }
        try:
            drive_async(evaluate_environment_binder(name, profile_id))
        except Exception as exc:  # noqa: BLE001 — open fails closed, once
            message = str(exc)
            error = (
                "unknown_evaluate_environment"
                if "unknown_evaluate_environment" in message
                else (getattr(exc, "kind", None) or type(exc).__name__)
            )
            return {
                "ok": False,
                "error": str(error),
                "profile_id": profile_id,
                "detail": message,
            }
        return None

    def mark_closed(self, session_id: str) -> SessionBinding | None:
        """Mark ``session_id`` closed under the registry lock and return its binding."""
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None:
                return None
            binding.closed = True
            return binding

    def finish_close(
        self,
        binding: SessionBinding,
        *,
        run_chain: ChainRunner,
        on_close_failure: CloseFailureRecorder,
    ) -> RpcPayload:
        """Run close chains and ``executor.close()`` fail-open on an already closed binding."""
        payload: dict[str, object] = {
            "session_id": binding.session_id,
            "profile_id": binding.profile_id,
            "executor_plugin": binding.executor_kind,
        }
        # The session is already closed; a reporting hook must not resurrect it.
        try:
            run_chain(binding, BEFORE_AGENT_CLOSE, payload)
        except Exception as exc:  # noqa: BLE001 — records agent_close_failed
            on_close_failure("before_agent_close", binding.session_id, exc)
        close = getattr(binding.executor, "close", None)
        if callable(close):
            try:
                close()
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                on_close_failure("executor.close", binding.session_id, exc)
        try:
            run_chain(binding, AFTER_AGENT_CLOSE, payload)
        except Exception as exc:  # noqa: BLE001 — records agent_close_failed
            on_close_failure("after_agent_close", binding.session_id, exc)
        return {"ok": True}

    def validate_before_effect(self, session_id: str) -> RpcPayload | None:
        """Verify session exists, is open, and belongs to this Attempt."""
        binding = self.get(session_id)
        if binding is None:
            return {"ok": False, "error": "unknown_session"}
        if binding.closed:
            return {"ok": False, "error": "session_closed"}
        if binding.attempt_id != self.attempt_id:
            return {"ok": False, "error": "cross_attempt_session"}
        return None

    def validate_for_enqueue(self, session_id: str) -> RpcPayload | None:
        """Validate session state while holding the admission lock during enqueue."""
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None:
                return {"ok": False, "error": "unknown_session"}
            if binding.closed:
                return {"ok": False, "error": "session_closed"}
            if self._run_sealed and binding.profile_id in self._run_profile_ids:
                return {
                    "ok": False,
                    "error": "solver_writers_stopped",
                    "profile_id": binding.profile_id,
                }
            return None

    def validate_for_claim(
        self, session_id: str
    ) -> tuple[SessionBinding | None, RpcPayload | None]:
        """Validate session state when claiming a running slot from the queue."""
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None or binding.closed:
                return None, {"ok": False, "error": "session_closed"}
            if self._run_sealed and binding.profile_id in self._run_profile_ids:
                return None, {
                    "ok": False,
                    "error": "solver_writers_stopped",
                    "profile_id": binding.profile_id,
                }
            return binding, None

    def overlap_blocked(self, binding: SessionBinding, running_session_ids: Iterable[str]) -> bool:
        """True if overlapping ``binding`` with ``running_session_ids`` violates executor safety."""
        other_ids = list(running_session_ids)
        if not other_ids:
            return False
        with self._lock:
            participants = [binding]
            for sid in other_ids:
                other = self._sessions.get(sid)
                if other is not None:
                    participants.append(other)
        return any(
            not bool(getattr(item.executor, "concurrent_sessions", False)) for item in participants
        )

    def record_handle(self, session_id: str, handle: InvocationHandle) -> None:
        """Register an evidence handle on its session binding."""
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is not None:
                binding.handles[handle.invocation_id] = handle
                binding.last_handle = handle

    def resolve_handle_for_observation(
        self, session_id: str, invocation_id: str | None
    ) -> tuple[InvocationHandle | None, str | None]:
        """Return ``(handle, None)`` or ``(None, error_code)`` for ``record_observation``."""
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None:
                return None, "unknown_session"
            if binding.closed:
                return None, "session_closed"
            if invocation_id:
                handle = binding.handles.get(str(invocation_id))
                if handle is None:
                    return None, "invocation_mismatch"
                return handle, None
            if binding.last_handle is None:
                return None, "no_invocation"
            return binding.last_handle, None

    def last_invocation_id(self, session_id: str) -> str | None:
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None or binding.last_handle is None:
                return None
            return binding.last_handle.invocation_id

    @staticmethod
    def prepare_executor(binding: SessionBinding) -> None:
        prepare = getattr(binding.executor, "prepare_invoke", None)
        if callable(prepare):
            prepare()

    def request_executor_cancel(
        self, session_id: str, *, on_cancel_failure: CloseFailureRecorder
    ) -> None:
        binding = self.get(session_id)
        if binding is None:
            return
        cancel = getattr(binding.executor, "cancel_invoke", None)
        if callable(cancel):
            try:
                cancel()
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                on_cancel_failure("cancel_invoke", session_id, exc)

    def _next_session_id(self, profile_id: str, actor: str | None, environment: str | None) -> str:
        env_key = environment or "main"
        actor_key = actor or "default"
        ordinal_key = (profile_id, actor_key, env_key)
        with self._lock:
            ordinal = self._ordinals.get(ordinal_key, 0) + 1
            self._ordinals[ordinal_key] = ordinal
        return f"sess_{profile_id}_{actor_key}_{env_key}_{ordinal}"
