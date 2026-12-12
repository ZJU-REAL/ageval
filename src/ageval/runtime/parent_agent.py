"""Parent-owned Agent Service: the only place an Agent invocation is allowed.

The task worker holds an opaque session id and a socket path. Everything that
could be abused stays here: the invocation quota, the wall deadline, the offline
gate, credential-free executor binding, and per-invocation evidence. A ceiling
is enforced *before* the external effect, so a task cannot spend its way past a
limit and apologise afterwards.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.store import AttemptEvidenceStore, InvocationHandle
from ageval.model.errors import fatal_invoke_failure
from ageval.runtime.activity_bridge import InvokeActivityBridge, activity_usage
from ageval.runtime.agent_binding import AgentBinderProtocol, UnknownProfileError
from ageval.runtime.agent_service_evidence import (
    begin_invoke_evidence,
    build_observation_event,
    public_tool_calls,
    seal_crash_evidence,
    seal_failure,
    seal_invoke_result,
)
from ageval.runtime.chains import ChainGraph, run_handlers
from ageval.runtime.clocks import clock_default
from ageval.runtime.offline import is_offline_agent
from ageval.runtime.quota_gate import (
    AgentInvocationQuota,
    InvokeAdmissionGate,
    InvokeCancelled,
    InvokeTicket,
)
from ageval.runtime.rpc_transport import (
    RpcPayload,
    invoke_refusal,
    preempt_refusal,
)
from ageval.runtime.session_store import SessionBinding, SessionStore
from ageval.runtime.slots import (
    AFTER_AGENT_INVOKE,
    BEFORE_AGENT_INVOKE,
    NORMALIZE_AGENT_RESULT,
)
from ageval.runtime.upstream_stall import (
    UpstreamStall,
    bind_stall,
    budget_seconds,
    cancellable_sleep,
    fatal_invoke_of,
    format_stall_progress_event,
    reset_stall,
    result_is_ok,
    result_is_repeatable,
    result_reason,
    result_stall_exhausted,
)

__all__ = [
    "AgentInvocationQuota",
    "InvokeCancelled",
    "ParentAgentService",
    "SessionBinding",
    "resolve_invoke_timeout_seconds",
]

_LOG = logging.getLogger(__name__)
_THREAD_LOOPS = threading.local()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def resolve_invoke_timeout_seconds(
    params: Mapping[str, object] | None = None,
    *,
    default: float | None = None,
) -> float:
    """Read ``parameters.agent_timeout_seconds``; non-positive falls back.

    The fallback is the ``invoke_timeout`` row. Garbage stays on that fallback
    and is not rejected.
    """
    fallback = clock_default("invoke_timeout") if default is None else float(default)
    data = params if isinstance(params, Mapping) else {}
    raw = data.get("agent_timeout_seconds")
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return value if value > 0 else fallback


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
    on_limit_reached: Callable[[str], Any] | None = None
    offline_env: str = "AGEVAL_OFFLINE_AGENT"
    invocations_completed: int = 0
    evaluate_environment_names: frozenset[str] | None = None
    evaluate_environment_binder: Any = None
    # Live progress for one stall. The CLI reuses the phase slot; this event is
    # the non-TTY line and the evidence the tests assert.
    on_progress: Callable[[dict[str, object]], Any] | None = None
    on_phase: Callable[[str, str], Any] | None = None
    on_phase_clock: Callable[[bool], None] | None = None
    # Suite preempt. Checked before a new model turn; an in-flight turn is not cut.
    preempt_requested: Callable[[], bool] | None = None
    record_stall_fact: Callable[[str, dict[str, Any]], None] | None = None
    task_id: str = ""
    attempt_index: int = 0
    activity: ActivityLog | None = None
    environment_reattached: bool = False
    checkpoint_capture: Callable[[int], Any] | None = None
    elapsed_ms_provider: Callable[[], float | int | None] | None = None
    read_partial: Callable[[], str | None] | None = None
    fatal_error: str | None = None
    # First fatal run-phase invoke in this Attempt. Sticky across sessions.
    fatal_invoke: tuple[str, str] | None = None
    # Attempt-scoped MCP recording proxy (set during environment phase when mcp_servers exist).
    mcp_proxy: Any = None
    _phase_clock_frozen: bool = field(default=False, repr=False)
    _stall_freezes: int = field(default=0, repr=False)
    _local: threading.local = field(default_factory=threading.local, repr=False)
    _monotonic: Callable[[], float] = field(default=time.monotonic, repr=False)
    _sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    _now: Callable[[], datetime] = field(default=_utc_now, repr=False)
    _lock: threading.RLock = field(init=False, repr=False)
    _sessions: SessionStore = field(init=False, repr=False)
    _gate: InvokeAdmissionGate = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.invoke_quota is None:
            self.invoke_quota = AgentInvocationQuota(limit=self.agent_invocation_limit)
        timeout = float(self.invoke_timeout_seconds)
        self.invoke_timeout_seconds = timeout if timeout > 0 else clock_default("invoke_timeout")
        self._lock = threading.RLock()
        self._gate = InvokeAdmissionGate(
            quota=self.invoke_quota,
            agent_concurrency=self.agent_concurrency,
            lock=self._lock,
        )
        self.agent_concurrency = self._gate.agent_concurrency
        self._sessions = SessionStore(
            attempt_id=self.attempt_id,
            binder=self.binder,
            lock=self._lock,
        )

    @property
    def _run_sealed(self) -> bool:
        return self._sessions.run_sealed

    @_run_sealed.setter
    def _run_sealed(self, value: bool) -> None:
        self._sessions.run_sealed = value

    @property
    def _run_profile_ids(self) -> set[str]:
        return self._sessions.run_profile_ids

    @property
    def _tickets(self) -> dict[str, InvokeTicket]:
        return self._gate.tickets

    # --- sessions ------------------------------------------------------------

    def seal_run(self) -> None:
        """Stop solver writers; keep the socket so evaluate can still invoke.

        Profiles that already opened a session during run may not invoke after
        gold lands. New profiles (e.g. ``judge``) still may. Queued solver
        invokes are dropped. In-flight solver invokes are cancelled and drained
        before this returns, so ``mark_writers_stopped`` happens after they stop.
        """
        session_ids = self._gate.drain_run_phase(
            on_seal=self._sessions.seal_run_profiles,
            cancel_executor=self._request_executor_cancel,
        )
        for session_id in session_ids:
            self.close_session(session_id=session_id)

    def seal_profile_ids(self, profile_ids: Iterable[str]) -> None:
        """Seal profiles that never opened a session (e.g. regrade skips run)."""
        self._sessions.seal_profile_ids(profile_ids)

    def open_session(
        self,
        *,
        profile_id: str,
        actor_id: str | None = None,
        environment: str | None = None,
    ) -> RpcPayload:
        if self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return {"ok": False, "error": "wall_time_exceeded", "profile_id": profile_id}
        bridge = self._activity_bridge()
        return self._sessions.open_session(
            profile_id=profile_id,
            actor_id=actor_id,
            environment=environment,
            evaluate_environment_names=self.evaluate_environment_names,
            evaluate_environment_binder=self.evaluate_environment_binder,
            drive_async=_drive,
            run_chain=self._chain,
            on_session_created=bridge.log_session,
        )

    def close_session(self, *, session_id: str) -> RpcPayload:
        binding = self._gate.drain_session(
            session_id=session_id,
            on_close=lambda: self._sessions.mark_closed(session_id),
            cancel_executor=self._request_executor_cancel,
        )
        if binding is None:
            return {"ok": True, "already": "missing"}
        return self._sessions.finish_close(
            binding,
            run_chain=self._chain,
            on_close_failure=self._note_close_failure,
        )

    def session_graph(self, session_id: str) -> ChainGraph | None:
        """The graph pinned to an open session (evidence / inspection)."""
        return self._sessions.session_graph(session_id)

    def open_session_ids(self) -> list[str]:
        return self._sessions.open_session_ids()

    # --- invoke & observations -----------------------------------------------

    def invoke(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any = None,
        messages: Any = None,
        request_id: str | None = None,
        turn_index: int | None = None,
    ) -> RpcPayload:
        bridge = self._activity_bridge()
        replay, fatal_error = bridge.replay_completed_invoke(
            session_id=session_id,
            prompt=prompt,
            tools=tools,
            messages=messages,
            request_id=request_id,
            remaining_after=self._remaining(),
            on_reopen_handle=self._sessions.record_handle,
        )
        if fatal_error is not None:
            self.fatal_error = fatal_error
        if replay is not None:
            return replay
        refusal = self._refuse_before_effect(session_id)
        if refusal is not None:
            return refusal
        admitted = self._gate.enqueue(
            session_id=session_id,
            prompt=prompt,
            tools=tools,
            messages=messages,
            request_id=request_id,
            turn_index=turn_index,
            validate_session=self._sessions.validate_for_enqueue,
            is_run_phase=lambda: not self._sessions.run_sealed,
        )
        if isinstance(admitted, dict):
            return admitted
        self._gate.wait_turn(
            admitted,
            check_claim=self._check_claim,
            already_admitted=lambda rid: (
                bridge.invoke_is_inflight(rid) or bridge.invoke_is_replayable(rid)
            ),
            on_quota_exhausted=lambda: self._note_run_limit("agent_invocations"),
        )
        if admitted.state == "terminal":
            assert admitted.result is not None
            return admitted.result
        self._local.ticket = admitted
        try:
            result = self._execute(admitted, bridge)
            admitted.result = result
            return result
        finally:
            self._local.ticket = None
            self._gate.complete(admitted)

    def cancel_request(self, *, session_id: str, request_id: str) -> RpcPayload:
        """Stop one invoke and return only after it is terminal."""
        return self._gate.cancel_request(
            session_id=session_id,
            request_id=request_id,
            cancel_executor=self._request_executor_cancel,
        )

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
    ) -> RpcPayload:
        """Attach a domain-tool observation to the last sealed invoke.

        Parent does not execute package tools. run.py calls this after
        Environment.get_response / ToolSet.call. No invoke quota.
        """
        call_id = str(tool_call_id or "").strip()
        if not call_id:
            return {"ok": False, "error": "missing_tool_call_id"}
        bridge = self._activity_bridge()
        observed = bridge.replay_observation(session_id, call_id)
        if observed is not None:
            return observed
        handle, err = self._sessions.resolve_handle_for_observation(session_id, invocation_id)
        if err is not None:
            return {"ok": False, "error": err}
        assert handle is not None
        text = content if isinstance(content, str) else json.dumps(content, default=str)
        event = build_observation_event(
            tool_call_id=call_id,
            function_name=function_name,
            content=text,
            error=bool(error),
            raw_output=raw_output,
        )
        handle.append_supplement(event)
        bridge.log_observation(
            session_id,
            call_id,
            content=text,
            function_name=str(function_name or ""),
            error=bool(error),
            raw_output=raw_output,
            last_invocation_id=self._sessions.last_invocation_id(session_id),
        )
        return {
            "ok": True,
            "invocation_id": handle.invocation_id,
            "tool_call_id": call_id,
        }

    def mcp_list_tools(self, *, server: str | None = None) -> RpcPayload:
        """List tools from the Attempt's configured MCP recording proxy."""
        if self._sessions.run_sealed:
            return {"ok": False, "error": "run_sealed", "tools": []}
        proxy = self.mcp_proxy
        if proxy is None:
            return {"ok": False, "error": "mcp_not_configured", "tools": []}
        try:
            tools = proxy.list_tools(server=server)
        except Exception as exc:  # noqa: BLE001 — wire boundary
            return {"ok": False, "error": str(exc), "tools": []}
        return {"ok": True, "tools": tools}

    def mcp_call_tool(
        self,
        *,
        server: str,
        name: str,
        arguments: Mapping[str, object] | None = None,
        session_id: str | None = None,
        tool_call_id: str | None = None,
        invocation_id: str | None = None,
    ) -> RpcPayload:
        """Execute an MCP ``tools/call`` through the recording proxy."""
        if self._sessions.run_sealed:
            return {"ok": False, "error": "run_sealed"}
        proxy = self.mcp_proxy
        if proxy is None:
            return {"ok": False, "error": "mcp_not_configured"}
        from ageval.runtime.mcp_proxy import extract_mcp_text_content

        bridge = self._activity_bridge()
        eff_session = (session_id or "").strip()
        inv_id = invocation_id
        if not inv_id and eff_session:
            inv_id = self._sessions.last_invocation_id(eff_session)
        invoke_req = bridge._invoke_request_for_invocation(inv_id) if inv_id else ""
        try:
            raw = proxy.call_tool(
                server,
                name,
                dict(arguments or {}),
                session_id=eff_session,
                invoke_request_id=invoke_req,
                tool_call_id=tool_call_id,
            )
        except Exception as exc:  # noqa: BLE001 — wire boundary
            return {"ok": False, "error": str(exc)}
        is_error = bool(raw.get("isError"))
        return {
            "ok": not is_error,
            "is_error": is_error,
            "server": server,
            "tool_name": name,
            "content": extract_mcp_text_content(raw),
            "structured_content": raw.get("structuredContent"),
            "raw_output": raw,
        }

    # --- execution & stall retry ---------------------------------------------

    def _execute(self, ticket: InvokeTicket, bridge: InvokeActivityBridge) -> RpcPayload:
        binding = self._sessions.get(ticket.session_id)
        assert binding is not None
        started = time.monotonic()
        resuming = bridge.invoke_is_inflight(ticket.request_id)
        handle, refused = self._open_invocation_handle(binding, ticket, bridge, resuming=resuming)
        if refused is not None:
            return self._failed(binding, handle, error=refused)
        if bridge.activity is not None and not resuming:
            bridge.log_invoke_inflight(binding, ticket, handle)
        scope = bridge.bind_activity_scope(binding, ticket.request_id)
        if resuming and scope is not None:
            bridge.reconcile_resume(scope)

        collect_dir = None if handle is None else handle.directory / "backend_raw"
        if collect_dir is not None:
            collect_dir.mkdir(parents=True, exist_ok=True)
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()

        if ticket.cancel.is_set():
            return self._settle_invoke(
                bridge, binding, ticket, handle, self._cancelled(binding, handle, started)
            )
        stall: UpstreamStall | None = None
        token: Any = None
        fatal_invoke: tuple[str, str] | None = None
        try:
            if self.mcp_proxy is not None:
                self.mcp_proxy.set_active_invoke(binding.session_id, ticket.request_id)
            sent = self._chain(binding, BEFORE_AGENT_INVOKE, ticket.prompt)
            stall = self._make_stall(binding)
            token = bind_stall(stall)
            result = self._run_with_stall_retry(
                binding, ticket, sent, stall, collect_dir=collect_dir, sentinels=sentinels
            )
            if ticket.run_phase and not result_is_ok(result):
                fatal_invoke = fatal_invoke_of(result)
                self._remember_fatal_invoke(fatal_invoke)
            result = self._chain(binding, AFTER_AGENT_INVOKE, result)
            result = self._chain(binding, NORMALIZE_AGENT_RESULT, result)
        except (InvokeCancelled, asyncio.CancelledError):
            return self._settle_invoke(
                bridge, binding, ticket, handle, self._cancelled(binding, handle, started)
            )
        except Exception as exc:  # noqa: BLE001 — a crash still leaves evidence
            if ticket.cancel.is_set():
                return self._settle_invoke(
                    bridge, binding, ticket, handle, self._cancelled(binding, handle, started)
                )
            return self._handle_crash(bridge, binding, ticket, handle, started, exc, fatal_invoke)
        finally:
            if self.mcp_proxy is not None:
                self.mcp_proxy.clear_active_invoke()
            if token is not None:
                reset_stall(token)
            if stall is not None and (stall.episode_open or stall.is_frozen):
                stall.abort()

        return self._seal_and_respond(
            bridge, binding, ticket, handle, result, started, fatal_invoke
        )

    def _run_with_stall_retry(
        self,
        binding: SessionBinding,
        ticket: InvokeTicket,
        sent: Any,
        stall: UpstreamStall,
        *,
        collect_dir: Path | None,
        sentinels: tuple[str, ...],
    ) -> Any:
        while True:
            if ticket.cancel.is_set():
                raise InvokeCancelled()
            self._sessions.prepare_executor(binding)
            if ticket.cancel.is_set():
                self._request_executor_cancel(ticket)
                raise InvokeCancelled()
            invoke_kwargs: dict[str, object] = {
                "timeout": self._invoke_timeout(),
                "collect_dir": collect_dir,
                "redaction_sentinels": sentinels,
            }
            if ticket.tools is not None:
                invoke_kwargs["tools"] = ticket.tools
            if ticket.messages is not None:
                invoke_kwargs["messages"] = ticket.messages
            result = binding.executor.invoke(sent, **invoke_kwargs)
            if ticket.cancel.is_set():
                raise InvokeCancelled()
            if result_is_ok(result):
                stall.end_resumed()
                return result
            if stall.claimed or result_stall_exhausted(result) or stall.disabled:
                return result
            if not result_is_repeatable(result):
                stall.mark_not_repeatable(result_reason(result))
                return result
            if stall.note_failure(result_reason(result)):
                stall.wait()
                continue
            return result

    def _open_invocation_handle(
        self,
        binding: SessionBinding,
        ticket: InvokeTicket,
        bridge: InvokeActivityBridge,
        *,
        resuming: bool,
    ) -> tuple[InvocationHandle | None, str | None]:
        if resuming:
            handle = bridge.reopen_logged_invocation(
                binding, ticket.request_id, on_reopen_handle=self._sessions.record_handle
            )
            if handle is not None:
                return handle, None
        return self._begin_evidence(
            binding, ticket.prompt, tools=ticket.tools, messages=ticket.messages
        )

    def _handle_crash(
        self,
        bridge: InvokeActivityBridge,
        binding: SessionBinding,
        ticket: InvokeTicket,
        handle: InvocationHandle | None,
        started: float,
        exc: Exception,
        fatal_invoke: tuple[str, str] | None,
    ) -> RpcPayload:
        latency = (time.monotonic() - started) * 1000.0
        kind = str(getattr(exc, "kind", None) or type(exc).__name__)
        detail = str(getattr(exc, "message", None) or exc).strip()[:500]
        if ticket.run_phase:
            fatal_invoke = fatal_invoke or fatal_invoke_failure(
                error=f"{type(exc).__name__}:{detail or exc}",
                failure=exc,
            )
            self._remember_fatal_invoke(fatal_invoke)
        seal_crash_evidence(handle, exc=exc, kind=kind, detail=detail, latency_ms=latency)
        return self._settle_invoke(
            bridge,
            binding,
            ticket,
            handle,
            self._failed(binding, handle, error=kind),
            fatal_invoke=fatal_invoke,
        )

    def _seal_and_respond(
        self,
        bridge: InvokeActivityBridge,
        binding: SessionBinding,
        ticket: InvokeTicket,
        handle: InvocationHandle | None,
        result: Any,
        started: float,
        fatal_invoke: tuple[str, str] | None,
    ) -> RpcPayload:
        latency = (time.monotonic() - started) * 1000.0
        if handle is not None:
            redaction_error = seal_invoke_result(handle, result=result, latency_ms=latency)
            if redaction_error is not None:
                return self._settle_invoke(
                    bridge,
                    binding,
                    ticket,
                    handle,
                    self._failed(binding, handle, error=redaction_error),
                    fatal_invoke=fatal_invoke,
                )
        with self._lock:
            self.invocations_completed += 1
        if handle is not None:
            self._sessions.record_handle(binding.session_id, handle)
        response: RpcPayload = {
            "ok": bool(result.ok),
            "error": result.error,
            "model": result.model,
            "text": (result.text or "")[-4000:],
            "structured": result.structured if isinstance(result.structured, dict) else None,
            "provider_session_handle": None,
            "remaining_after": self._remaining(),
            "invocation_id": handle.invocation_id if handle else None,
            "evidence_relative": handle.relative_path if handle else None,
            "tool_calls": public_tool_calls(result),
            "usage": activity_usage(result.usage),
        }
        return self._settle_invoke(
            bridge, binding, ticket, handle, response, fatal_invoke=fatal_invoke
        )

    def _settle_invoke(
        self,
        bridge: InvokeActivityBridge,
        binding: SessionBinding,
        ticket: InvokeTicket,
        handle: InvocationHandle | None,
        response: RpcPayload,
        *,
        fatal_invoke: tuple[str, str] | None = None,
    ) -> RpcPayload:
        self._remember_fatal_invoke(fatal_invoke)
        return bridge.settle_invoke(binding, ticket, handle, response, fatal_invoke=fatal_invoke)

    def _cancelled(
        self, binding: SessionBinding, handle: InvocationHandle | None, started: float
    ) -> RpcPayload:
        latency = (time.monotonic() - started) * 1000.0
        if handle is not None:
            seal_failure(handle, status="cancelled", error="invoke_cancelled", latency_ms=latency)
        return self._failed(binding, handle, error="invoke_cancelled")

    def _remember_fatal_invoke(self, failure: tuple[str, str] | None) -> None:
        if self.fatal_invoke is None and failure is not None:
            self.fatal_invoke = failure

    # --- guards & stall controls ---------------------------------------------

    def _refuse_before_effect(self, session_id: str) -> RpcPayload | None:
        """Every reason to refuse before anything external happens."""
        if self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return invoke_refusal("wall_time_exceeded")
        if self._preempt_now():
            return preempt_refusal()
        if is_offline_agent(env_name=self.offline_env):
            return invoke_refusal("offline_forced")
        return self._sessions.validate_before_effect(session_id)

    def _check_claim(self, ticket: InvokeTicket) -> RpcPayload | None:
        """Validate session, clock, preempt, offline, and overlap before slot claim."""
        binding, refusal = self._sessions.validate_for_claim(ticket.session_id)
        if refusal is not None:
            return refusal
        assert binding is not None
        if ticket.run_phase and self._wall_expired():
            self._note_run_limit("wall_time_seconds")
            return invoke_refusal("wall_time_exceeded")
        if ticket.run_phase and self._preempt_now():
            return preempt_refusal()
        if is_offline_agent(env_name=self.offline_env):
            return invoke_refusal("offline_forced")
        running = self._gate.running_session_ids(exclude_request_id=ticket.request_id)
        if self._sessions.overlap_blocked(binding, running):
            return {"ok": False, "error": "executor_not_concurrent"}
        return None

    def _preempt_now(self) -> bool:
        probe = self.preempt_requested
        return bool(probe()) if callable(probe) else False

    def _wall_expired(self) -> bool:
        if self._phase_clock_frozen:
            return False
        return self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic

    def _note_run_limit(self, name: str) -> None:
        """Tell the Attempt which run-phase limit was enforced. First one wins upstream."""
        if self._sessions.run_sealed:
            return
        callback = self.on_limit_reached
        if callable(callback):
            callback(name)

    def _remaining(self) -> int:
        return self._gate.remaining()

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
        phase = "evaluate" if self._sessions.run_sealed else "run"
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
        cancellable_sleep(
            seconds,
            sleep_fn=self._sleep,
            cancel_event=None if ticket is None else ticket.cancel,
            cancelled_exc=InvokeCancelled,
        )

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

    def _request_executor_cancel(self, ticket: InvokeTicket) -> None:
        self._sessions.request_executor_cancel(
            ticket.session_id, on_cancel_failure=self._note_close_failure
        )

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
        event, label = format_stall_progress_event(
            payload,
            task_id=self.task_id,
            attempt_index=self.attempt_index,
            default_phase="evaluate" if self._sessions.run_sealed else "run",
        )
        phase_cb = self.on_phase
        if callable(phase_cb) and label:
            phase_cb("started", label)
        progress = self.on_progress
        if callable(progress):
            progress(event)

    # --- evidence & activity bridge ------------------------------------------

    def _activity_bridge(self) -> InvokeActivityBridge:
        return InvokeActivityBridge(
            activity=self.activity,
            evidence_store=self.evidence_store,
            environment_reattached=self.environment_reattached,
            checkpoint_capture=self.checkpoint_capture,
            elapsed_ms_provider=self.elapsed_ms_provider,
            read_partial=self.read_partial,
        )

    def _begin_evidence(
        self,
        binding: SessionBinding,
        prompt: str,
        *,
        tools: Any = None,
        messages: Any = None,
    ) -> tuple[InvocationHandle | None, str | None]:
        """Open the invocation record. A redaction failure refuses the invoke."""
        return begin_invoke_evidence(
            self.evidence_store,
            profile_id=binding.profile_id,
            executor_kind=binding.executor_kind,
            model=binding.model,
            surface="evaluate" if self._sessions.run_sealed else "agent",
            prompt=prompt,
            actor_id=binding.actor_id,
            tools=tools,
            messages=messages,
        )

    def _failed(
        self, binding: SessionBinding, handle: InvocationHandle | None, *, error: str
    ) -> RpcPayload:
        with self._lock:
            self.invocations_completed += 1
        if handle is not None:
            self._sessions.record_handle(binding.session_id, handle)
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


def _drive(coro: Any) -> Any:
    """Run an async chain from this sync path without dropping it."""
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
