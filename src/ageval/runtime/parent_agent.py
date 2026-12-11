"""Parent-owned Agent Service: the only place an Agent invocation is allowed.

The task worker holds an opaque session id and a socket path. Everything that
could be abused stays here: the invocation quota, the wall deadline, the offline
gate, credential-free executor binding, and per-invocation evidence. A ceiling
is enforced *before* the external effect, so a task cannot spend its way past a
limit and apologise afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ageval.evidence.redaction import RedactionError, redact_and_assert
from ageval.evidence.store import AttemptEvidenceStore, InvocationHandle
from ageval.model.errors import (
    FATAL_INVOKE_PAYLOAD_KEY,
    TransportStall,
    fatal_invoke_failure,
    is_fatal_invoke_payload,
)
from ageval.runtime.agent_binding import AgentBinderProtocol, UnknownProfileError
from ageval.runtime.agent_service_evidence import (
    seal_failure,
    seal_invoke_result,
    write_invoke_request,
)
from ageval.runtime.chains import ChainGraph, run_handlers
from ageval.runtime.clocks import clock_default
from ageval.runtime.offline import is_offline_agent
from ageval.runtime.slots import (
    AFTER_AGENT_CLOSE,
    AFTER_AGENT_INVOKE,
    AFTER_AGENT_OPEN,
    BEFORE_AGENT_CLOSE,
    BEFORE_AGENT_INVOKE,
    BEFORE_AGENT_OPEN,
    NORMALIZE_AGENT_RESULT,
)
from ageval.runtime.upstream_stall import UpstreamStall, bind_stall, budget_seconds, reset_stall


def _utc_now() -> datetime:
    return datetime.now(UTC)


_LOG = logging.getLogger(__name__)
_THREAD_LOOPS = threading.local()

# Parent-egress judges: environment= does not attach. In-box exec (oneshot / dsh)
# still targets the named scoring host.
_PARENT_EGRESS_EXECUTORS = frozenset({"openai-http", "anthropic-http"})


def resolve_invoke_timeout_seconds(
    params: dict[str, Any] | None = None,
    *,
    default: float | None = None,
) -> float:
    """Read ``parameters.agent_timeout_seconds``; non-positive falls back.

    The fallback is the ``invoke_timeout`` row. Garbage stays on that fallback
    and is not rejected.
    """
    fallback = clock_default("invoke_timeout") if default is None else float(default)
    data = params if isinstance(params, dict) else {}
    raw = data.get("agent_timeout_seconds")
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return value if value > 0 else fallback


@dataclass
class AgentInvocationQuota:
    """Pre-effect invoke budget for one Attempt. No refund on failure.

    Thread-safe because the socket server answers each worker call on its own
    thread, and the ceiling must hold across all of them.
    """

    limit: int
    _used: int = field(default=0, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self.limit = max(0, int(self.limit))

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.limit - self._used)

    def try_consume(self) -> bool:
        """Reserve one slot. False when the ceiling is already exhausted."""
        with self._lock:
            if self._used >= self.limit:
                return False
            self._used += 1
            return True

    def restore_used(self, used: int) -> None:
        """Set the counter from invokes already admitted in ``activity.jsonl``."""
        with self._lock:
            self._used = max(0, int(used))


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


class InvokeCancelled(Exception):
    """Caller or seal stopped this invoke before the executor finished."""


@dataclass
class _Ticket:
    """One admitted parent invoke. Queued work has not called the executor."""

    request_id: str
    session_id: str
    prompt: str
    tools: Any
    messages: Any
    run_phase: bool
    arrival: int
    turn_index: int | None = None
    state: str = "queued"
    cancel: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None


@dataclass
class ParentAgentService:
    """Process-local parent authority for one Attempt's Agent invocations."""

    attempt_id: str  # Runtime-owned; never taken from the worker
    binder: AgentBinderProtocol
    agent_invocation_limit: int
    agent_concurrency: int = 1
    invoke_quota: AgentInvocationQuota | None = None
    evidence_store: AttemptEvidenceStore | None = None
    # Current phase clock (monotonic seconds); checked before each external invoke.
    deadline_monotonic: float | None = None
    invoke_timeout_seconds: float = clock_default("invoke_timeout")
    # First run-phase limit only. Evaluate-phase refusals do not call it.
    on_limit_reached: Any = None
    offline_env: str = "AGEVAL_OFFLINE_AGENT"
    invocations_completed: int = 0
    _sessions: dict[str, SessionBinding] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _run_sealed: bool = field(default=False, repr=False)
    _run_profile_ids: set[str] = field(default_factory=set, repr=False)
    evaluate_environment_names: frozenset[str] | None = None
    evaluate_environment_binder: Any = None
    # Live progress for one stall. The CLI reuses the phase slot; this event is
    # the non-TTY line and the evidence the tests assert.
    on_progress: Any = None
    on_phase: Any = None
    on_phase_clock: Callable[[bool], None] | None = None
    # Suite preempt. Checked before a new model turn; an in-flight turn is not cut.
    preempt_requested: Callable[[], bool] | None = None
    record_stall_fact: Callable[[str, dict[str, Any]], None] | None = None
    task_id: str = ""
    attempt_index: int = 0
    activity: Any = None
    environment_reattached: bool = False
    checkpoint_capture: Any = None
    elapsed_ms_provider: Any = None
    read_partial: Any = None
    fatal_error: str | None = None
    # First fatal run-phase invoke in this Attempt. Sticky across sessions.
    fatal_invoke: tuple[str, str] | None = None
    _ordinals: dict[tuple[str, str, str], int] = field(default_factory=dict, repr=False)
    _phase_clock_frozen: bool = field(default=False, repr=False)
    _stall_freezes: int = field(default=0, repr=False)
    _tickets: dict[str, _Ticket] = field(default_factory=dict, repr=False)
    _session_queues: dict[str, list[str]] = field(default_factory=dict, repr=False)
    _pending_cancels: dict[str, threading.Event] = field(default_factory=dict, repr=False)
    _arrival: int = field(default=0, repr=False)
    _running_run: int = field(default=0, repr=False)
    _running_eval: int = field(default=0, repr=False)
    _local: threading.local = field(default_factory=threading.local, repr=False)
    _monotonic: Any = field(default=time.monotonic, repr=False)
    _sleep: Any = field(default=time.sleep, repr=False)
    _now: Any = field(default=_utc_now, repr=False)
    _cond: threading.Condition = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.invoke_quota is None:
            self.invoke_quota = AgentInvocationQuota(limit=self.agent_invocation_limit)
        timeout = float(self.invoke_timeout_seconds)
        self.invoke_timeout_seconds = timeout if timeout > 0 else clock_default("invoke_timeout")
        if int(self.agent_concurrency) < 1:
            raise ValueError("agent_concurrency must be >= 1")
        self.agent_concurrency = int(self.agent_concurrency)
        self._cond = threading.Condition(self._lock)

    # --- sessions ------------------------------------------------------------

    def seal_run(self) -> None:
        """Stop solver writers; keep the socket so evaluate can still invoke.

        Profiles that already opened a session during run may not invoke after
        gold lands. New profiles (e.g. ``judge``) still may. Queued solver
        invokes are dropped. In-flight solver invokes are cancelled and drained
        before this returns, so ``mark_writers_stopped`` happens after they stop.
        """
        with self._cond:
            self._run_sealed = True
            self._run_profile_ids = {binding.profile_id for binding in self._sessions.values()}
            session_ids = [sid for sid, binding in self._sessions.items() if not binding.closed]
            run_tickets = [
                ticket
                for ticket in self._tickets.values()
                if ticket.run_phase and ticket.state != "terminal"
            ]
            for ticket in run_tickets:
                ticket.cancel.set()
            for event in self._pending_cancels.values():
                event.set()
            self._pending_cancels.clear()
            self._cond.notify_all()
        for ticket in run_tickets:
            self._request_executor_cancel(ticket)
        for ticket in run_tickets:
            ticket.finished.wait()
        for session_id in session_ids:
            self.close_session(session_id=session_id)

    def seal_profile_ids(self, profile_ids: Iterable[str]) -> None:
        """Seal profiles that never opened a session.

        Regrade skips the run phase, so the solver has no session to close.
        Evaluate may still open any profile that is not in this set.
        """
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
    ) -> dict[str, Any]:
        if self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return {"ok": False, "error": "wall_time_exceeded", "profile_id": profile_id}
        with self._lock:
            if self._run_sealed and profile_id in self._run_profile_ids:
                return {
                    "ok": False,
                    "error": "solver_writers_stopped",
                    "profile_id": profile_id,
                }
        actor = str(actor_id).strip() if actor_id and str(actor_id).strip() else None
        targeted = self._target_evaluate_environment(profile_id, environment)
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

        env_key = environment or "main"
        actor_key = actor or "default"
        ordinal_key = (profile_id, actor_key, env_key)
        with self._lock:
            ordinal = self._ordinals.get(ordinal_key, 0) + 1
            self._ordinals[ordinal_key] = ordinal
        session_id = f"sess_{profile_id}_{actor_key}_{env_key}_{ordinal}"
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
        self._log_session(binding, environment)
        with self._lock:
            self._sessions[binding.session_id] = binding

        meta: dict[str, Any] = {
            "session_id": binding.session_id,
            "profile_id": profile_id,
            "executor_plugin": binding.executor_kind,
            "actor_id": actor,
        }
        try:
            self._chain(binding, BEFORE_AGENT_OPEN, meta)
            self._chain(binding, AFTER_AGENT_OPEN, meta)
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

    def _target_evaluate_environment(
        self,
        profile_id: str,
        environment: str | None,
    ) -> dict[str, Any] | None:
        """Bind ACP attach to a named scoring host. HTTP judges ignore the name."""
        name = str(environment).strip() if environment else ""
        names = self.evaluate_environment_names
        if not name:
            if not names or not self._run_sealed:
                return None
            try:
                omitted = self.binder.profile(profile_id)
            except UnknownProfileError:
                return {"ok": False, "error": "unknown_profile", "profile_id": profile_id}
            if str(omitted.get("executor") or "") in _PARENT_EGRESS_EXECUTORS:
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
        if str(row.get("executor") or "") in _PARENT_EGRESS_EXECUTORS:
            return None
        if not self._run_sealed:
            return {
                "ok": False,
                "error": "unknown_evaluate_environment",
                "profile_id": profile_id,
            }
        binder = self.evaluate_environment_binder
        if binder is None:
            return {
                "ok": False,
                "error": "unknown_evaluate_environment",
                "profile_id": profile_id,
            }
        try:
            _drive(binder(name, profile_id))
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

    def close_session(self, *, session_id: str) -> dict[str, Any]:
        with self._cond:
            binding = self._sessions.get(session_id)
            if binding is None:
                return {"ok": True, "already": "missing"}
            binding.closed = True
            waiting = [
                self._tickets[request_id]
                for request_id in self._session_queues.get(session_id, ())
                if request_id in self._tickets and self._tickets[request_id].state != "terminal"
            ]
            for ticket in waiting:
                ticket.cancel.set()
            self._cond.notify_all()
        for ticket in waiting:
            self._request_executor_cancel(ticket)
        for ticket in waiting:
            ticket.finished.wait()

        payload: dict[str, Any] = {
            "session_id": session_id,
            "profile_id": binding.profile_id,
            "executor_plugin": binding.executor_kind,
        }
        # The session is already closed; a reporting hook must not resurrect it.
        try:
            self._chain(binding, BEFORE_AGENT_CLOSE, payload)
        except Exception as exc:  # noqa: BLE001 — records agent_close_failed
            self._note_close_failure("before_agent_close", session_id, exc)
        close = getattr(binding.executor, "close", None)
        if callable(close):
            try:
                close()
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                self._note_close_failure("executor.close", session_id, exc)
        try:
            self._chain(binding, AFTER_AGENT_CLOSE, payload)
        except Exception as exc:  # noqa: BLE001 — records agent_close_failed
            self._note_close_failure("after_agent_close", session_id, exc)
        return {"ok": True}

    def session_graph(self, session_id: str) -> ChainGraph | None:
        """The graph pinned to an open session (evidence / inspection)."""
        with self._lock:
            binding = self._sessions.get(session_id)
        return None if binding is None else binding.graph

    def open_session_ids(self) -> list[str]:
        with self._lock:
            return [sid for sid, binding in self._sessions.items() if not binding.closed]

    # --- invoke --------------------------------------------------------------

    def invoke(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any = None,
        messages: Any = None,
        request_id: str | None = None,
        turn_index: int | None = None,
    ) -> dict[str, Any]:
        replay = self._replay_completed_invoke(
            session_id,
            prompt,
            tools,
            messages,
            request_id,
        )
        if replay is not None:
            return replay
        refusal = self._refuse_before_effect(session_id)
        if refusal is not None:
            return refusal
        admitted = self._enqueue(
            session_id=session_id,
            prompt=prompt,
            tools=tools,
            messages=messages,
            request_id=request_id,
            turn_index=turn_index,
        )
        if isinstance(admitted, dict):
            return admitted
        self._wait_turn(admitted)
        if admitted.state == "terminal":
            assert admitted.result is not None
            return admitted.result
        self._local.ticket = admitted
        try:
            result = self._execute(admitted)
            admitted.result = result
            return result
        finally:
            self._local.ticket = None
            self._complete(admitted)

    def cancel_request(self, *, session_id: str, request_id: str) -> dict[str, Any]:
        """Stop one invoke and return only after it is terminal.

        A request that has not been read yet leaves a tombstone, so a late
        frame cannot start the executor. The local wait covers the socket race;
        the tombstone covers a frame that arrives after that wait.
        """
        rid = str(request_id or "").strip()
        if not rid:
            return {"ok": False, "error": "missing_request_id"}
        pending: threading.Event | None = None
        with self._cond:
            ticket = self._tickets.get(rid)
            if ticket is None:
                pending = threading.Event()
                self._pending_cancels[rid] = pending
            elif ticket.session_id != session_id:
                return {"ok": False, "error": "invocation_mismatch"}
            else:
                ticket.cancel.set()
                self._cond.notify_all()
        if pending is not None:
            pending.wait(timeout=1.0)
            return {"ok": True, "drained": True}
        assert ticket is not None
        self._request_executor_cancel(ticket)
        ticket.finished.wait()
        return {"ok": True, "drained": True}

    def _execute(self, ticket: _Ticket) -> dict[str, Any]:
        with self._lock:
            binding = self._sessions[ticket.session_id]
        prompt = ticket.prompt
        tools = ticket.tools
        messages = ticket.messages
        started = time.monotonic()
        resuming = self._invoke_is_inflight(ticket.request_id)
        if resuming:
            handle = self._reopen_logged_invocation(binding, ticket.request_id)
            refused = None
            if handle is None:
                handle, refused = self._begin_evidence(
                    binding, prompt, tools=tools, messages=messages
                )
        else:
            handle, refused = self._begin_evidence(binding, prompt, tools=tools, messages=messages)
        if refused is not None:
            return self._failed(binding, handle, error=refused)
        if self.activity is not None and not resuming:
            self._log_invoke_inflight(binding, ticket, handle)
        scope = self._bind_activity_scope(binding, ticket.request_id)
        if resuming and scope is not None:
            self._reconcile_resume(scope)

        collect_dir = None if handle is None else handle.directory / "backend_raw"
        if collect_dir is not None:
            collect_dir.mkdir(parents=True, exist_ok=True)
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()

        stall: UpstreamStall | None = None
        token: Any = None
        fatal_invoke: tuple[str, str] | None = None
        try:
            if ticket.cancel.is_set():
                raise InvokeCancelled()
            sent = self._chain(binding, BEFORE_AGENT_INVOKE, prompt)
            stall = self._make_stall(binding)
            token = bind_stall(stall)
            while True:
                if ticket.cancel.is_set():
                    raise InvokeCancelled()
                self._prepare_executor(binding)
                if ticket.cancel.is_set():
                    self._request_executor_cancel(ticket)
                    raise InvokeCancelled()
                invoke_kwargs: dict[str, Any] = {
                    "timeout": self._invoke_timeout(),
                    "collect_dir": collect_dir,
                    "redaction_sentinels": sentinels,
                }
                if tools is not None:
                    invoke_kwargs["tools"] = tools
                if messages is not None:
                    invoke_kwargs["messages"] = messages
                result = binding.executor.invoke(sent, **invoke_kwargs)
                if ticket.cancel.is_set():
                    raise InvokeCancelled()
                if _result_ok(result):
                    stall.end_resumed()
                    break
                if stall.claimed or _result_stall_exhausted(result):
                    break
                if stall.disabled:
                    break
                if not _result_repeatable(result):
                    stall.mark_not_repeatable(_result_reason(result))
                    break
                if stall.note_failure(_result_reason(result)):
                    stall.wait()
                    continue
                break
            if ticket.run_phase and not _result_ok(result):
                fatal_invoke = _fatal_invoke_of(result)
                self._remember_fatal_invoke(fatal_invoke)
            result = self._chain(binding, AFTER_AGENT_INVOKE, result)
            result = self._chain(binding, NORMALIZE_AGENT_RESULT, result)
        except InvokeCancelled:
            return self._settle_invoke(
                binding, ticket, handle, self._cancelled(binding, handle, started)
            )
        except asyncio.CancelledError:
            # BaseException, so the handler below does not see it.
            # A threadsafe future raises concurrent.futures.CancelledError instead.
            return self._settle_invoke(
                binding, ticket, handle, self._cancelled(binding, handle, started)
            )
        except Exception as exc:  # noqa: BLE001 — a crash still leaves evidence
            if ticket.cancel.is_set():
                return self._settle_invoke(
                    binding, ticket, handle, self._cancelled(binding, handle, started)
                )
            latency = (time.monotonic() - started) * 1000.0
            kind = str(getattr(exc, "kind", None) or type(exc).__name__)
            detail = str(getattr(exc, "message", None) or exc).strip()[:500]
            if ticket.run_phase:
                fatal_invoke = fatal_invoke or fatal_invoke_failure(
                    error=f"{type(exc).__name__}:{detail or exc}",
                    failure=exc,
                )
                self._remember_fatal_invoke(fatal_invoke)
            if handle is not None:
                event = {
                    "type": "lifecycle",
                    "phase": "crash",
                    "error_type": type(exc).__name__,
                    "kind": kind,
                    "source": "agent_service",
                }
                if detail:
                    event["detail"] = detail
                handle.append_event(event)
                seal_failure(handle, status="crash", error=kind, latency_ms=latency)
            return self._settle_invoke(
                binding,
                ticket,
                handle,
                self._failed(binding, handle, error=kind),
                fatal_invoke=fatal_invoke,
            )
        finally:
            if token is not None:
                reset_stall(token)
            if stall is not None and (stall.episode_open or stall.is_frozen):
                stall.abort()

        latency = (time.monotonic() - started) * 1000.0
        if handle is not None:
            redaction_error = seal_invoke_result(handle, result=result, latency_ms=latency)
            if redaction_error is not None:
                return self._settle_invoke(
                    binding,
                    ticket,
                    handle,
                    self._failed(binding, handle, error=redaction_error),
                    fatal_invoke=fatal_invoke,
                )

        with self._lock:
            self.invocations_completed += 1
            if handle is not None:
                binding.last_handle = handle
                binding.handles[handle.invocation_id] = handle
        return self._settle_invoke(
            binding,
            ticket,
            handle,
            {
                "ok": bool(result.ok),
                "error": result.error,
                "model": result.model,
                "text": (result.text or "")[-4000:],
                "structured": result.structured if isinstance(result.structured, dict) else None,
                "provider_session_handle": None,
                "remaining_after": self._remaining(),
                "invocation_id": handle.invocation_id if handle else None,
                "evidence_relative": handle.relative_path if handle else None,
                "tool_calls": _public_tool_calls(result),
                "usage": _activity_usage(result.usage),
            },
            fatal_invoke=fatal_invoke,
        )

    def _cancelled(
        self, binding: SessionBinding, handle: InvocationHandle | None, started: float
    ) -> dict[str, Any]:
        latency = (time.monotonic() - started) * 1000.0
        if handle is not None:
            seal_failure(handle, status="cancelled", error="invoke_cancelled", latency_ms=latency)
        return self._failed(binding, handle, error="invoke_cancelled")

    def _enqueue(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any,
        messages: Any,
        request_id: str | None,
        turn_index: int | None = None,
    ) -> _Ticket | dict[str, Any]:
        rid = (
            request_id.strip()
            if isinstance(request_id, str) and request_id.strip()
            else f"req_{uuid.uuid4().hex[:16]}"
        )
        with self._cond:
            pending = self._pending_cancels.pop(rid, None)
            if pending is not None:
                pending.set()
                return _refusal("invoke_cancelled")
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
            self._arrival += 1
            ticket = _Ticket(
                request_id=rid,
                session_id=session_id,
                prompt=prompt,
                tools=tools,
                messages=messages,
                run_phase=not self._run_sealed,
                arrival=self._arrival,
                turn_index=turn_index,
            )
            self._tickets[rid] = ticket
            self._session_queues.setdefault(session_id, []).append(rid)
            self._cond.notify_all()
            return ticket

    def _wait_turn(self, ticket: _Ticket) -> None:
        with self._cond:
            while ticket.state == "queued":
                if ticket.cancel.is_set():
                    self._abort_queued(ticket, _refusal("invoke_cancelled"))
                    return
                if not self._ready(ticket):
                    self._cond.wait()
                    continue
                refused = self._claim(ticket)
                if refused is not None:
                    self._abort_queued(ticket, refused)
                    return
                return

    def _ready(self, ticket: _Ticket) -> bool:
        queue = self._session_queues.get(ticket.session_id, [])
        if not queue or queue[0] != ticket.request_id:
            return False
        if ticket.run_phase:
            return self._running_run < self.agent_concurrency
        return self._running_eval < 1

    def _claim(self, ticket: _Ticket) -> dict[str, Any] | None:
        """Reserve the running slot. Caller holds ``_cond``. None means running."""
        binding = self._sessions.get(ticket.session_id)
        if binding is None or binding.closed:
            return {"ok": False, "error": "session_closed"}
        if self._run_sealed and binding.profile_id in self._run_profile_ids:
            return {
                "ok": False,
                "error": "solver_writers_stopped",
                "profile_id": binding.profile_id,
            }
        if ticket.run_phase and self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return _refusal("wall_time_exceeded")
        if ticket.run_phase and self._preempt_now():
            return _preempt_refusal()
        if is_offline_agent(env_name=self.offline_env):
            return _refusal("offline_forced")
        if self._overlap_blocked(ticket, binding):
            return {"ok": False, "error": "executor_not_concurrent"}
        if ticket.run_phase:
            assert self.invoke_quota is not None
            already = self._invoke_is_inflight(ticket.request_id) or self._invoke_is_replayable(
                ticket.request_id
            )
            if not already and not self.invoke_quota.try_consume():
                self._note_run_limit("agent_invocations")
                return {"ok": False, "error": "agent_invocation_limit"}
        ticket.state = "running"
        if ticket.run_phase:
            self._running_run += 1
        else:
            self._running_eval += 1
        return None

    def _overlap_blocked(self, ticket: _Ticket, binding: SessionBinding) -> bool:
        others = [
            other
            for other in self._tickets.values()
            if other.state == "running" and other.request_id != ticket.request_id
        ]
        if not others:
            return False
        participants = [binding]
        for other in others:
            other_binding = self._sessions.get(other.session_id)
            if other_binding is not None:
                participants.append(other_binding)
        return any(
            not bool(getattr(item.executor, "concurrent_sessions", False)) for item in participants
        )

    def _abort_queued(self, ticket: _Ticket, result: dict[str, Any]) -> None:
        queue = self._session_queues.get(ticket.session_id)
        if queue and ticket.request_id in queue:
            queue.remove(ticket.request_id)
        ticket.state = "terminal"
        ticket.result = result
        ticket.finished.set()
        self._cond.notify_all()

    def _complete(self, ticket: _Ticket) -> None:
        with self._cond:
            if ticket.state == "running":
                if ticket.run_phase:
                    self._running_run -= 1
                else:
                    self._running_eval -= 1
            queue = self._session_queues.get(ticket.session_id)
            if queue and ticket.request_id in queue:
                queue.remove(ticket.request_id)
            ticket.state = "terminal"
            ticket.finished.set()
            self._cond.notify_all()

    def _prepare_executor(self, binding: SessionBinding) -> None:
        prepare = getattr(binding.executor, "prepare_invoke", None)
        if callable(prepare):
            prepare()

    def _request_executor_cancel(self, ticket: _Ticket) -> None:
        with self._lock:
            binding = self._sessions.get(ticket.session_id)
        if binding is None:
            return
        cancel = getattr(binding.executor, "cancel_invoke", None)
        if callable(cancel):
            try:
                cancel()
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                self._note_close_failure("cancel_invoke", ticket.session_id, exc)

    def record_observation(
        self,
        *,
        session_id: str,
        tool_call_id: str,
        content: str,
        invocation_id: str | None = None,
        function_name: str | None = None,
        raw_output: Any = None,
        error: bool = False,
    ) -> dict[str, Any]:
        """Attach a domain-tool observation to the last sealed invoke.

        Parent does not execute package tools. run.py calls this after
        Environment.get_response / ToolSet.call. No invoke quota.
        """
        call_id = str(tool_call_id or "").strip()
        if not call_id:
            return {"ok": False, "error": "missing_tool_call_id"}
        observed = self._replay_observation(session_id, call_id)
        if observed is not None:
            return observed
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is None:
                return {"ok": False, "error": "unknown_session"}
            if binding.closed:
                return {"ok": False, "error": "session_closed"}
            if invocation_id:
                handle = binding.handles.get(str(invocation_id))
                if handle is None:
                    return {"ok": False, "error": "invocation_mismatch"}
            else:
                handle = binding.last_handle
        if handle is None:
            return {"ok": False, "error": "no_invocation"}
        text = content if isinstance(content, str) else json.dumps(content, default=str)
        event: dict[str, Any] = {
            "kind": "tool",
            "phase": "update",
            "tool_call_id": call_id,
            "function_name": str(function_name or ""),
            "content": text,
            "status": "failed" if error else "completed",
            "source": "ageval",
        }
        if raw_output is not None:
            event["raw_output"] = raw_output
        handle.append_supplement(event)
        self._log_observation(
            session_id,
            call_id,
            content=text,
            function_name=str(function_name or ""),
            error=bool(error),
            raw_output=raw_output,
            invocation_id=handle.invocation_id,
        )
        return {
            "ok": True,
            "invocation_id": handle.invocation_id,
            "tool_call_id": call_id,
        }

    # --- activity ------------------------------------------------------------

    def _log_session(self, binding: SessionBinding, environment: str | None) -> None:
        if self.activity is None:
            return
        if self.activity.session_record(binding.session_id) is not None:
            return
        self.activity.append(
            request_id=binding.session_id,
            kind="session",
            status="completed",
            payload={
                "session_id": binding.session_id,
                "profile_id": binding.profile_id,
                "actor_id": binding.actor_id,
                "environment": environment,
                "executor_kind": binding.executor_kind,
                "native_session_id": None,
            },
        )

    def _replay_completed_invoke(
        self,
        session_id: str,
        prompt: str,
        tools: Any,
        messages: Any,
        request_id: str | None,
    ) -> dict[str, Any] | None:
        if self.activity is None or not isinstance(request_id, str) or not request_id.strip():
            return None
        rid = request_id.strip()
        if self.activity.latest_status(kind="invoke", request_id=rid) != "completed":
            return None
        if not self._invoke_inputs_match(rid, prompt, tools, messages):
            self.fatal_error = "session_alignment_mismatch"
            return {"ok": False, "error": "session_alignment_mismatch"}
        completed = self.activity.records_for(kind="invoke", request_id=rid)[-1]
        payload = completed.payload
        if payload.get("session_id") != session_id:
            return None
        if is_fatal_invoke_payload(payload):
            return None
        inv = payload.get("invocation_id")
        if isinstance(inv, str):
            self._reopen_logged_invocation_id(session_id, inv)
        inherited = payload.get("inherited") is True
        text = payload.get("text") if isinstance(payload.get("text"), str) else ""
        structured = payload.get("structured")
        calls = payload.get("tool_calls")
        return {
            "ok": bool(payload.get("ok")),
            "error": payload.get("error"),
            "model": str(payload.get("model") or ""),
            "usage": None
            if inherited
            else payload.get("usage")
            if isinstance(payload.get("usage"), dict)
            else None,
            "text": text[-4000:],
            "structured": structured if isinstance(structured, dict) else None,
            "provider_session_handle": None,
            "remaining_after": self._remaining(),
            "invocation_id": inv if isinstance(inv, str) else None,
            "evidence_relative": None,
            "tool_calls": calls if isinstance(calls, list) else [],
        }

    def _invoke_inputs_match(self, request_id: str, prompt: str, tools: Any, messages: Any) -> bool:
        assert self.activity is not None
        inflight = None
        for record in self.activity.records_for(kind="invoke", request_id=request_id):
            if record.status == "in_flight":
                inflight = record
        if inflight is None:
            return True
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()
        stored_prompt = inflight.payload.get("prompt")
        try:
            cleaned_prompt = redact_and_assert(prompt, extra_sentinels=sentinels)
        except RedactionError:
            return False
        return (
            stored_prompt == cleaned_prompt
            and inflight.payload.get("tools_digest") == self._value_digest(tools)
            and inflight.payload.get("messages_digest") == self._value_digest(messages)
        )

    def _value_digest(self, value: Any) -> str:
        from ageval.evidence.activity import canonical_digest

        if value is None:
            return canonical_digest(None)
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()
        try:
            cleaned = redact_and_assert(value, extra_sentinels=sentinels)
        except RedactionError:
            cleaned = None
        return canonical_digest(cleaned)

    def _invoke_is_inflight(self, request_id: str) -> bool:
        if self.activity is None:
            return False
        return self.activity.latest_status(kind="invoke", request_id=request_id) == "in_flight"

    def _invoke_is_replayable(self, request_id: str) -> bool:
        if self.activity is None:
            return False
        records = self.activity.records_for(kind="invoke", request_id=request_id)
        if not records or records[-1].status != "completed":
            return False
        return not is_fatal_invoke_payload(records[-1].payload)

    def _turn_of(self, binding: SessionBinding, ticket: _Ticket) -> int:
        if isinstance(ticket.turn_index, int) and not isinstance(ticket.turn_index, bool):
            return ticket.turn_index
        prefix = f"req_{binding.session_id}_turn_"
        if ticket.request_id.startswith(prefix) and ticket.request_id[len(prefix) :].isdigit():
            return int(ticket.request_id[len(prefix) :])
        return 1

    def _log_invoke_inflight(
        self, binding: SessionBinding, ticket: _Ticket, handle: InvocationHandle | None
    ) -> None:
        if self.activity is None:
            return
        self.activity.append(
            request_id=ticket.request_id,
            kind="invoke",
            status="in_flight",
            payload={
                "session_id": binding.session_id,
                "turn_index": self._turn_of(binding, ticket),
                "prompt": ticket.prompt,
                "tools_digest": self._value_digest(ticket.tools),
                "messages_digest": self._value_digest(ticket.messages),
                "explicit_messages": ticket.messages,
                "invocation_id": None if handle is None else handle.invocation_id,
            },
        )

    def _bind_activity_scope(self, binding: SessionBinding, request_id: str) -> Any:
        if self.activity is None:
            return None
        from ageval.evidence.activity import ActivityScope

        scope = ActivityScope(
            self.activity,
            session_id=binding.session_id,
            invoke_request_id=request_id,
            environment_reattached=self.environment_reattached,
        )
        scope.elapsed_ms_provider = self.elapsed_ms_provider
        bind = getattr(binding.executor, "bind_activity", None)
        if callable(bind):
            bind(scope)
        else:
            binding.executor.activity = scope
        scope.capture = self.checkpoint_capture
        return scope

    def _reconcile_resume(self, scope: Any) -> None:
        from ageval.evidence.activity import reconcile_inflight_tail

        raw_partial = self.read_partial() if callable(self.read_partial) else None
        partial = raw_partial if isinstance(raw_partial, str) else None
        reconcile_inflight_tail(scope, partial_output=partial, prepare=self._checkpoint_prepare())

    def _checkpoint_prepare(self) -> Any:
        capture = self.checkpoint_capture

        def prepare(seq: int) -> dict[str, Any]:
            if not callable(capture):
                return {}
            return {"checkpoint_seq": capture(seq)}

        return prepare

    def _settle_invoke(
        self,
        binding: SessionBinding,
        ticket: _Ticket,
        handle: InvocationHandle | None,
        response: dict[str, Any],
        *,
        fatal_invoke: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        self._remember_fatal_invoke(fatal_invoke)
        if self.activity is None:
            return response
        if self.activity.latest_status(kind="invoke", request_id=ticket.request_id) != "in_flight":
            return response
        elapsed = self.elapsed_ms_provider() if callable(self.elapsed_ms_provider) else None
        text = response.get("text") if isinstance(response.get("text"), str) else ""
        structured = response.get("structured")
        calls = response.get("tool_calls")
        payload: dict[str, Any] = {
            "session_id": binding.session_id,
            "turn_index": self._turn_of(binding, ticket),
            "ok": bool(response.get("ok")),
            "text": text,
            "structured": structured if isinstance(structured, dict) else None,
            "tool_calls": calls if isinstance(calls, list) else [],
            "usage": _activity_usage(response.get("usage")),
            "error": response.get("error") if isinstance(response.get("error"), str) else None,
            "checkpoint_seq": None,
            "invocation_id": handle.invocation_id
            if handle is not None
            else response.get("invocation_id"),
        }
        if fatal_invoke is not None:
            payload[FATAL_INVOKE_PAYLOAD_KEY] = fatal_invoke[0]
        if isinstance(elapsed, int | float) and not isinstance(elapsed, bool):
            payload["elapsed_ms"] = float(elapsed)
        self.activity.append(
            request_id=ticket.request_id,
            kind="invoke",
            status="completed",
            payload=payload,
            prepare=self._checkpoint_prepare(),
        )
        return response

    def _remember_fatal_invoke(self, failure: tuple[str, str] | None) -> None:
        if self.fatal_invoke is None and failure is not None:
            self.fatal_invoke = failure

    def _reopen_logged_invocation(
        self, binding: SessionBinding, request_id: str
    ) -> InvocationHandle | None:
        if self.activity is None:
            return None
        inv = None
        for record in self.activity.records_for(kind="invoke", request_id=request_id):
            raw = record.payload.get("invocation_id")
            if isinstance(raw, str) and raw:
                inv = raw
        if inv is None:
            return None
        return self._reopen_logged_invocation_id(binding.session_id, inv)

    def _reopen_logged_invocation_id(
        self, session_id: str, invocation_id: str
    ) -> InvocationHandle | None:
        if self.evidence_store is None:
            return None
        handle = self.evidence_store.reopen_invocation(invocation_id)
        if handle is None:
            return None
        with self._lock:
            binding = self._sessions.get(session_id)
            if binding is not None:
                binding.handles[handle.invocation_id] = handle
                binding.last_handle = handle
        return handle

    def _replay_observation(self, session_id: str, tool_call_id: str) -> dict[str, Any] | None:
        if self.activity is None:
            return None
        request_id = f"obs_{session_id}_{tool_call_id}"
        if self.activity.latest_status(kind="tool_call", request_id=request_id) != "completed":
            return None
        return {"ok": True, "tool_call_id": tool_call_id, "replayed": True}

    def _log_observation(
        self,
        session_id: str,
        tool_call_id: str,
        *,
        content: str,
        function_name: str,
        error: bool,
        raw_output: Any,
        invocation_id: str,
    ) -> None:
        if self.activity is None:
            return
        request_id = f"obs_{session_id}_{tool_call_id}"
        if self.activity.latest_status(kind="tool_call", request_id=request_id) == "completed":
            return
        with self._lock:
            binding = self._sessions.get(session_id)
        invoke_request_id = ""
        if binding is not None and binding.last_handle is not None:
            invoke_request_id = self._invoke_request_for_invocation(
                binding.last_handle.invocation_id
            )
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="in_flight",
            payload={
                "session_id": session_id,
                "invoke_request_id": invoke_request_id,
                "tool_call_id": tool_call_id,
                "tool_name": function_name or "domain",
                "tool_kind": "domain",
                "arguments": {},
                "replay_safe": False,
                "system_effect": False,
                "timeout_sec": None,
                "deadline_utc": None,
            },
        )
        completed_payload: dict[str, Any] = {
            "session_id": session_id,
            "invoke_request_id": invoke_request_id,
            "tool_call_id": tool_call_id,
            "outcome": "error" if error else "ok",
            "exit_code": None,
            "content": content,
            "stderr": None,
            "raw_output": raw_output,
            "checkpoint_seq": None,
        }
        provider = self.elapsed_ms_provider
        if callable(provider):
            elapsed = provider()
            if not isinstance(elapsed, bool) and isinstance(elapsed, int | float):
                completed_payload["elapsed_ms"] = float(elapsed)
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="completed",
            payload=completed_payload,
            prepare=self._checkpoint_prepare(),
        )
        del invocation_id

    def _invoke_request_for_invocation(self, invocation_id: str) -> str:
        if self.activity is None:
            return ""
        for record in reversed(self.activity.records):
            if record.kind != "invoke":
                continue
            if record.payload.get("invocation_id") == invocation_id:
                return record.request_id
        return ""

    # --- guards --------------------------------------------------------------

    def _refuse_before_effect(self, session_id: str) -> dict[str, Any] | None:
        """Every reason to refuse before anything external happens."""
        if self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return _refusal("wall_time_exceeded")
        if self._preempt_now():
            return _preempt_refusal()
        if is_offline_agent(env_name=self.offline_env):
            return _refusal("offline_forced")
        with self._lock:
            binding = self._sessions.get(session_id)
        if binding is None:
            return {"ok": False, "error": "unknown_session"}
        if binding.closed:
            return {"ok": False, "error": "session_closed"}
        if binding.attempt_id != self.attempt_id:
            return {"ok": False, "error": "cross_attempt_session"}
        return None

    def _preempt_now(self) -> bool:
        probe = self.preempt_requested
        if not callable(probe):
            return False
        return bool(probe())

    def _wall_expired(self) -> bool:
        if self._phase_clock_frozen:
            return False
        return self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic

    def _note_run_limit(self, name: str) -> None:
        """Tell the Attempt which run-phase limit was enforced. First one wins upstream."""
        if self._run_sealed:
            return
        callback = self.on_limit_reached
        if callable(callback):
            callback(name)

    def _remaining(self) -> int:
        assert self.invoke_quota is not None
        return self.invoke_quota.remaining

    def _invoke_timeout(self) -> float:
        """Task ceiling, operator override, then whatever wall time is left."""
        timeout = float(self.invoke_timeout_seconds)
        override = os.environ.get("AGEVAL_AGENT_INVOKE_TIMEOUT", "").strip()
        if override:
            with contextlib.suppress(ValueError):
                parsed = float(override)
                if parsed > 0:
                    timeout = parsed
        timeout = max(1.0, timeout)
        if self._phase_clock_frozen or self.deadline_monotonic is None:
            return timeout
        remaining = self.deadline_monotonic - time.monotonic()
        return 0.1 if remaining <= 0 else min(timeout, remaining)

    def _make_stall(self, binding: SessionBinding) -> UpstreamStall:
        from ageval.config.profiles import executor_plugin_options

        options: Mapping[str, Any] = {}
        try:
            row = self.binder.profile(binding.profile_id)
        except UnknownProfileError:
            row = {}
        if isinstance(row, Mapping):
            options = executor_plugin_options(row)
        stall_fn = getattr(self.binder, "stall_budget_raw", None)
        if callable(stall_fn):
            raw = stall_fn(row if isinstance(row, Mapping) else {}, options)
        else:
            raw = options.get("upstream_stall_seconds")
        phase = "evaluate" if self._run_sealed else "run"
        return UpstreamStall(
            budget_seconds=budget_seconds(raw),
            phase=phase,
            monotonic=self._monotonic,
            sleep=self._sleep_for_stall,
            now=self._now,
            on_event=self._emit_stall,
            on_freeze=lambda: self._set_phase_clock_frozen(True),
            on_thaw=lambda: self._set_phase_clock_frozen(False),
            on_fact=self._record_stall_fact,
        )

    def _sleep_for_stall(self, seconds: float) -> None:
        """Run the injected stall sleep, but return when this invoke is cancelled."""
        ticket = getattr(self._local, "ticket", None)
        if ticket is not None and ticket.cancel.is_set():
            raise InvokeCancelled()
        if ticket is None:
            self._sleep(seconds)
            return
        done = threading.Event()
        error: list[BaseException] = []

        def _run() -> None:
            try:
                self._sleep(seconds)
            except BaseException as exc:  # noqa: BLE001 — re-raised on the invoke thread
                error.append(exc)
            finally:
                done.set()

        threading.Thread(target=_run, name="ageval-stall-sleep", daemon=True).start()
        while not done.wait(0.05):
            if ticket.cancel.is_set():
                raise InvokeCancelled()
        if error:
            raise error[0]
        if ticket.cancel.is_set():
            raise InvokeCancelled()

    def _set_phase_clock_frozen(self, frozen: bool) -> None:
        """Freeze before the ctx snapshot; thaw the deadline before clearing the flag.

        Overlapping stalls each notify the phase clock. The clock stays frozen
        until the last one resumes, and the flag drops only after that thaw.
        """
        with self._lock:
            if frozen:
                self._stall_freezes += 1
                if self._stall_freezes == 1:
                    self._phase_clock_frozen = True
            elif self._stall_freezes > 0:
                self._stall_freezes -= 1
        hook = self.on_phase_clock
        if callable(hook):
            hook(frozen)
        if frozen:
            return
        with self._lock:
            if self._stall_freezes == 0:
                self._phase_clock_frozen = False

    def _note_close_failure(self, slot: str, session_id: str, exc: BaseException) -> None:
        """A closed session stays closed. The fact is the typed outcome."""
        self._record_stall_fact(
            "agent_close_failed",
            {
                "slot": slot,
                "session_id": session_id,
                "error": f"{type(exc).__name__}: {exc}",
            },
        )
        _LOG.exception("%s failed (fail-open) session_id=%s", slot, session_id)

    def _record_stall_fact(self, name: str, detail: dict[str, Any]) -> None:
        callback = self.record_stall_fact
        if callable(callback):
            callback(name, detail)

    def _emit_stall(self, payload: Mapping[str, Any]) -> None:
        outcome = str(payload.get("outcome") or "")
        phase = str(payload.get("phase") or ("evaluate" if self._run_sealed else "run"))
        event = {
            "type": "upstream_stall",
            "task_id": self.task_id,
            "attempt_index": self.attempt_index,
            "state": "upstream_stall",
            "outcome": outcome,
            "seconds_until_next": int(payload.get("seconds_until_next") or 0),
            "remaining_budget": int(payload.get("remaining_budget") or 0),
            "phase": phase,
            "reason": str(payload.get("reason") or ""),
        }
        label = "upstream_stall" if outcome in {"started", "wait"} else phase
        phase_cb = self.on_phase
        if callable(phase_cb) and label:
            phase_cb("started", label)
        progress = self.on_progress
        if callable(progress):
            progress(event)

    # --- evidence ------------------------------------------------------------

    def _begin_evidence(
        self,
        binding: SessionBinding,
        prompt: str,
        *,
        tools: Any = None,
        messages: Any = None,
    ) -> tuple[InvocationHandle | None, str | None]:
        """Open the invocation record. A redaction failure refuses the invoke."""
        if self.evidence_store is None:
            return None, None
        handle = self.evidence_store.begin_invocation(
            profile_id=binding.profile_id,
            executor_kind=binding.executor_kind,
            model=binding.model,
            surface="evaluate" if self._run_sealed else "agent",
        )
        try:
            write_invoke_request(
                handle,
                prompt=prompt,
                profile_id=binding.profile_id,
                kind=binding.executor_kind,
                model=binding.model,
                actor_id=binding.actor_id,
                tools=tools,
                messages=messages,
            )
        except RedactionError:
            # The store already sealed this invocation as redaction_failed.
            return handle, "redaction_failed"
        return handle, None

    def _failed(
        self, binding: SessionBinding, handle: InvocationHandle | None, *, error: str
    ) -> dict[str, Any]:
        with self._lock:
            self.invocations_completed += 1
            if handle is not None:
                binding.last_handle = handle
                binding.handles[handle.invocation_id] = handle
        return {
            "ok": False,
            "error": error,
            "model": binding.model,
            "text": "",
            "structured": None,
            "provider_session_handle": None,
            "remaining_after": self._remaining(),
            "invocation_id": handle.invocation_id if handle else None,
            "evidence_relative": handle.relative_path if handle else None,
            "tool_calls": [],
        }

    # --- chains --------------------------------------------------------------

    def _chain(self, binding: SessionBinding, slot: str, value: Any) -> Any:
        """Run one locked chain slot on this synchronous invoke path."""
        handlers = binding.graph.chain(slot) if binding.graph is not None else []
        if not handlers:
            return value
        return _drive(run_handlers(handlers, value, ctx=binding))


def _activity_usage(raw: Any) -> dict[str, Any] | None:
    """Sealed usage for an invoke record. Absent usage stays absent."""
    if raw is None:
        return None
    from ageval.model.usage import to_sealed_document

    return to_sealed_document(raw)


def _public_tool_calls(result: Any) -> list[dict[str, Any]]:
    raw = getattr(result, "tool_calls", None) or ()
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict) and str(item.get("name") or ""):
            out.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "arguments": item.get("arguments")
                    if isinstance(item.get("arguments"), dict)
                    else {},
                }
            )
    return out


def _result_ok(result: Any) -> bool:
    return bool(getattr(result, "ok", False))


def _result_repeatable(result: Any) -> bool:
    if not bool(getattr(result, "repeatable", True)):
        return False
    return isinstance(getattr(result, "failure", None), TransportStall)


def _result_reason(result: Any) -> str:
    error = getattr(result, "error", None)
    return "" if error is None else str(error)


def _fatal_invoke_of(result: Any) -> tuple[str, str] | None:
    failure = getattr(result, "failure", None)
    metadata = getattr(result, "metadata", None)
    return fatal_invoke_failure(
        error=_result_reason(result) or None,
        failure=failure if isinstance(failure, BaseException) else None,
        metadata=metadata if isinstance(metadata, Mapping) else None,
    )


def _result_stall_exhausted(result: Any) -> bool:
    if str(getattr(result, "error", "") or "") == "stall_exhausted":
        return True
    meta = getattr(result, "metadata", None)
    return isinstance(meta, dict) and bool(meta.get("stall_exhausted"))


def _refusal(error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": error,
        "text": "",
        "structured": None,
        "provider_session_handle": None,
        "tool_calls": [],
    }


def _preempt_refusal():
    """The next turn must not start. The completed turn is already in the log."""
    body = _refusal("attempt_preempted")
    body["preempted"] = True
    return body


def _drive(coro: Any) -> Any:
    """Run an async chain from this sync path without dropping it."""
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(_THREAD_LOOPS, "loop", None)
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            _THREAD_LOOPS.loop = loop
        return loop.run_until_complete(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()
