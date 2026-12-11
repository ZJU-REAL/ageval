"""Unit tests for AgentInvocationQuota and InvokeAdmissionGate."""

from __future__ import annotations

import threading
import time

import pytest

from ageval.runtime.quota_gate import (
    AgentInvocationQuota,
    InvalidConcurrencyError,
    InvokeAdmissionGate,
    InvokeTicket,
)


def _enqueue(
    gate: InvokeAdmissionGate,
    *,
    session_id: str,
    request_id: str,
    run_phase: bool = True,
) -> InvokeTicket:
    admitted = gate.enqueue(
        session_id=session_id,
        prompt="p",
        tools=None,
        messages=None,
        request_id=request_id,
        turn_index=1,
        validate_session=lambda _sid: None,
        is_run_phase=lambda: run_phase,
    )
    assert isinstance(admitted, InvokeTicket)
    return admitted


def test_quota_accounting_and_restore() -> None:
    quota = AgentInvocationQuota(limit=3)
    assert quota.remaining == 3
    assert quota.try_consume() is True
    assert quota.remaining == 2
    quota.restore_used(2)
    assert quota.remaining == 1
    assert quota.try_consume() is True
    assert quota.try_consume() is False
    quota.restore_used(-10)
    assert quota.remaining == 3


def test_invalid_concurrency_is_rejected() -> None:
    with pytest.raises(InvalidConcurrencyError):
        InvokeAdmissionGate(quota=AgentInvocationQuota(limit=2), agent_concurrency=0)


def test_cancel_tombstone_blocks_late_enqueue() -> None:
    gate = InvokeAdmissionGate(quota=AgentInvocationQuota(limit=2), agent_concurrency=1)
    cancel_result: dict[str, object] = {}

    def _cancel() -> None:
        cancel_result.update(
            gate.cancel_request(
                session_id="s1", request_id="req_late", cancel_executor=lambda _t: None
            )
        )

    canceller = threading.Thread(target=_cancel, daemon=True)
    canceller.start()
    time.sleep(0.05)
    refused = gate.enqueue(
        session_id="s1",
        prompt="late",
        tools=None,
        messages=None,
        request_id="req_late",
        turn_index=1,
        validate_session=lambda _sid: None,
        is_run_phase=lambda: True,
    )
    canceller.join(2.0)
    assert not canceller.is_alive()
    assert isinstance(refused, dict)
    assert refused["error"] == "invoke_cancelled"
    assert cancel_result == {"ok": True, "drained": True}
    assert gate.remaining() == 2


def test_cancel_request_validates_id_and_session() -> None:
    gate = InvokeAdmissionGate(quota=AgentInvocationQuota(limit=2), agent_concurrency=1)
    assert gate.cancel_request(
        session_id="s1", request_id=" ", cancel_executor=lambda _t: None
    ) == {"ok": False, "error": "missing_request_id"}

    _enqueue(gate, session_id="s1", request_id="req_1")
    assert gate.cancel_request(
        session_id="s2", request_id="req_1", cancel_executor=lambda _t: None
    ) == {"ok": False, "error": "invocation_mismatch"}


def test_eval_phase_stays_serial_even_when_run_concurrency_is_higher() -> None:
    gate = InvokeAdmissionGate(quota=AgentInvocationQuota(limit=0), agent_concurrency=4)
    first = _enqueue(gate, session_id="j1", request_id="eval_1", run_phase=False)
    second = _enqueue(gate, session_id="j2", request_id="eval_2", run_phase=False)

    gate.wait_turn(
        first,
        check_claim=lambda _t: None,
        already_admitted=lambda _r: False,
        on_quota_exhausted=lambda: None,
    )
    assert first.state == "running"
    assert gate.running_session_ids(exclude_request_id="other") == ["j1"]

    entered_second = threading.Event()

    def _wait_second() -> None:
        gate.wait_turn(
            second,
            check_claim=lambda _t: None,
            already_admitted=lambda _r: False,
            on_quota_exhausted=lambda: None,
        )
        entered_second.set()

    worker = threading.Thread(target=_wait_second, daemon=True)
    worker.start()
    assert not entered_second.wait(0.05)
    gate.complete(first)
    assert entered_second.wait(1.0)
    assert second.state == "running"
    gate.complete(second)
    worker.join(1.0)


def test_drain_run_phase_cancels_run_tickets_and_calls_seal_callback() -> None:
    gate = InvokeAdmissionGate(quota=AgentInvocationQuota(limit=4), agent_concurrency=2)
    run_ticket = _enqueue(gate, session_id="s1", request_id="run_1", run_phase=True)
    eval_ticket = _enqueue(gate, session_id="j1", request_id="eval_1", run_phase=False)
    cancelled: list[str] = []

    def _wait_run() -> None:
        gate.wait_turn(
            run_ticket,
            check_claim=lambda _t: None,
            already_admitted=lambda _r: False,
            on_quota_exhausted=lambda: None,
        )
        if run_ticket.state == "running":
            run_ticket.cancel.wait(2.0)
            gate.complete(run_ticket)

    worker = threading.Thread(target=_wait_run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 1.0
    while run_ticket.state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert run_ticket.state == "running"

    drained = gate.drain_run_phase(
        on_seal=lambda: ["s1"],
        cancel_executor=lambda t: cancelled.append(t.request_id),
    )
    worker.join(2.0)
    assert drained == ["s1"]
    assert cancelled == ["run_1"]
    assert run_ticket.state == "terminal"
    assert eval_ticket.cancel.is_set() is False
