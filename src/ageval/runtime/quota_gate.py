"""Pre-effect invocation quota, concurrency gating, and ticket lifecycle.

Enforces two independent ceilings before an executor is ever invoked:
- ``agent_invocations``: non-refundable run-phase invoke budget.
- ``agent_concurrency``: maximum overlapping run-phase invokes (evaluate stays serial at 1),
  with per-session FIFO ordering and synchronous cancellation/draining.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ageval.runtime.rpc_transport import (
    RpcPayload,
    invoke_refusal,
)


class InvokeCancelled(Exception):
    """Caller or seal stopped this invoke before the executor finished."""


class InvalidConcurrencyError(ValueError):
    """Raised when ``agent_concurrency`` is configured below 1."""

    def __init__(self) -> None:
        super().__init__("agent_concurrency must be >= 1")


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
class InvokeTicket:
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
    result: RpcPayload | None = None


class InvokeAdmissionGate:
    """Coordinates per-session FIFO queues, concurrency caps, quota, and cancels.

    An optional shared ``threading.RLock`` may be injected so callers composing
    this gate with a session registry can execute seal/close transitions
    atomically under one condition lock.
    """

    def __init__(
        self,
        *,
        quota: AgentInvocationQuota,
        agent_concurrency: int = 1,
        lock: threading.RLock | None = None,
    ) -> None:
        if int(agent_concurrency) < 1:
            raise InvalidConcurrencyError()
        self.quota = quota
        self.agent_concurrency = int(agent_concurrency)
        self.lock = lock if lock is not None else threading.RLock()
        self.condition = threading.Condition(self.lock)
        self._tickets: dict[str, InvokeTicket] = {}
        self._session_queues: dict[str, list[str]] = {}
        self._pending_cancels: dict[str, threading.Event] = {}
        self._arrival = 0
        self._running_run = 0
        self._running_eval = 0

    @property
    def tickets(self) -> dict[str, InvokeTicket]:
        """Active and terminal tickets keyed by ``request_id``."""
        return self._tickets

    def remaining(self) -> int:
        return self.quota.remaining

    def running_session_ids(self, *, exclude_request_id: str) -> list[str]:
        """Session IDs of currently running invokes other than ``exclude_request_id``."""
        with self.condition:
            return [
                ticket.session_id
                for ticket in self._tickets.values()
                if ticket.state == "running" and ticket.request_id != exclude_request_id
            ]

    def enqueue(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any,
        messages: Any,
        request_id: str | None,
        turn_index: int | None,
        validate_session: Callable[[str], RpcPayload | None],
        is_run_phase: Callable[[], bool],
    ) -> InvokeTicket | RpcPayload:
        """Admit a request into its session FIFO queue, honouring cancel tombstones."""
        rid = (
            request_id.strip()
            if isinstance(request_id, str) and request_id.strip()
            else f"req_{uuid.uuid4().hex[:16]}"
        )
        with self.condition:
            pending = self._pending_cancels.pop(rid, None)
            if pending is not None:
                pending.set()
                return invoke_refusal("invoke_cancelled")
            refusal = validate_session(session_id)
            if refusal is not None:
                return refusal
            self._arrival += 1
            ticket = InvokeTicket(
                request_id=rid,
                session_id=session_id,
                prompt=prompt,
                tools=tools,
                messages=messages,
                run_phase=is_run_phase(),
                arrival=self._arrival,
                turn_index=turn_index,
            )
            self._tickets[rid] = ticket
            self._session_queues.setdefault(session_id, []).append(rid)
            self.condition.notify_all()
            return ticket

    def wait_turn(
        self,
        ticket: InvokeTicket,
        *,
        check_claim: Callable[[InvokeTicket], RpcPayload | None],
        already_admitted: Callable[[str], bool],
        on_quota_exhausted: Callable[[], None],
    ) -> None:
        """Block until ``ticket`` is at the head of its queue and claims a running slot.

        If cancelled or refused before running, transitions ``ticket`` directly to
        ``terminal`` with ``ticket.result`` populated.
        """
        with self.condition:
            while ticket.state == "queued":
                if ticket.cancel.is_set():
                    self._abort_queued(ticket, invoke_refusal("invoke_cancelled"))
                    return
                if not self._is_ready(ticket):
                    self.condition.wait()
                    continue
                refused = check_claim(ticket)
                if refused is not None:
                    self._abort_queued(ticket, refused)
                    return
                if (
                    ticket.run_phase
                    and not already_admitted(ticket.request_id)
                    and not self.quota.try_consume()
                ):
                    on_quota_exhausted()
                    self._abort_queued(ticket, {"ok": False, "error": "agent_invocation_limit"})
                    return
                ticket.state = "running"
                if ticket.run_phase:
                    self._running_run += 1
                else:
                    self._running_eval += 1
                return

    def complete(self, ticket: InvokeTicket) -> None:
        """Release the running slot and wake any queued tickets."""
        with self.condition:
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
            self.condition.notify_all()

    def cancel_request(
        self,
        *,
        session_id: str,
        request_id: str,
        cancel_executor: Callable[[InvokeTicket], None],
    ) -> RpcPayload:
        """Stop one invoke and return only after it is terminal.

        A request that has not been read yet leaves a tombstone, so a late
        frame cannot start the executor. The local wait covers the socket race;
        the tombstone covers a frame that arrives after that wait.
        """
        rid = str(request_id or "").strip()
        if not rid:
            return {"ok": False, "error": "missing_request_id"}
        pending: threading.Event | None = None
        ticket: InvokeTicket | None = None
        with self.condition:
            ticket = self._tickets.get(rid)
            if ticket is None:
                pending = threading.Event()
                self._pending_cancels[rid] = pending
            elif ticket.session_id != session_id:
                return {"ok": False, "error": "invocation_mismatch"}
            else:
                ticket.cancel.set()
                self.condition.notify_all()
        if pending is not None:
            pending.wait(timeout=1.0)
            return {"ok": True, "drained": True}
        assert ticket is not None
        cancel_executor(ticket)
        ticket.finished.wait()
        return {"ok": True, "drained": True}

    def drain_run_phase(
        self,
        *,
        on_seal: Callable[[], list[str]],
        cancel_executor: Callable[[InvokeTicket], None],
    ) -> list[str]:
        """Atomically run ``on_seal`` and cancel/drain all non-terminal run-phase tickets."""
        with self.condition:
            session_ids = on_seal()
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
            self.condition.notify_all()
        for ticket in run_tickets:
            cancel_executor(ticket)
        for ticket in run_tickets:
            ticket.finished.wait()
        return session_ids

    def drain_session[TBinding](
        self,
        *,
        session_id: str,
        on_close: Callable[[], TBinding | None],
        cancel_executor: Callable[[InvokeTicket], None],
    ) -> TBinding | None:
        """Atomically run ``on_close`` and cancel/drain non-terminal tickets for ``session_id``."""
        with self.condition:
            binding = on_close()
            if binding is None:
                return None
            waiting = [
                self._tickets[request_id]
                for request_id in self._session_queues.get(session_id, ())
                if request_id in self._tickets and self._tickets[request_id].state != "terminal"
            ]
            for ticket in waiting:
                ticket.cancel.set()
            self.condition.notify_all()
        for ticket in waiting:
            cancel_executor(ticket)
        for ticket in waiting:
            ticket.finished.wait()
        return binding

    def _is_ready(self, ticket: InvokeTicket) -> bool:
        queue = self._session_queues.get(ticket.session_id, [])
        if not queue or queue[0] != ticket.request_id:
            return False
        if ticket.run_phase:
            return self._running_run < self.agent_concurrency
        return self._running_eval < 1

    def _abort_queued(self, ticket: InvokeTicket, result: RpcPayload) -> None:
        queue = self._session_queues.get(ticket.session_id)
        if queue and ticket.request_id in queue:
            queue.remove(ticket.request_id)
        ticket.state = "terminal"
        ticket.result = result
        ticket.finished.set()
        self.condition.notify_all()
