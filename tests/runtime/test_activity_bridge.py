"""Unit tests for InvokeActivityBridge replay, alignment, and observation logging."""

from __future__ import annotations

from pathlib import Path

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.store import AttemptEvidenceStore
from ageval.runtime.activity_bridge import InvokeActivityBridge
from ageval.runtime.chains import HandlerRefLike
from ageval.runtime.quota_gate import InvokeTicket
from ageval.runtime.session_store import SessionBinding


class _EmptyGraph:
    def __init__(self) -> None:
        self.chains: dict[str, list[HandlerRefLike]] = {}

    def chain(self, slot: str) -> list[HandlerRefLike]:
        return self.chains.get(slot, [])


def _binding(session_id: str = "sess_solver_default_main_1") -> SessionBinding:
    return SessionBinding(
        session_id=session_id,
        attempt_id="attempt_a",
        profile_id="solver",
        model="m",
        executor_kind="scripted",
        executor=object(),
        graph=_EmptyGraph(),
    )


def _ticket(
    *,
    session_id: str = "sess_solver_default_main_1",
    request_id: str = "req_sess_solver_default_main_1_turn_3",
    prompt: str = "hello",
    turn_index: int | None = None,
) -> InvokeTicket:
    return InvokeTicket(
        request_id=request_id,
        session_id=session_id,
        prompt=prompt,
        tools=None,
        messages=None,
        run_phase=True,
        arrival=1,
        turn_index=turn_index,
    )


def test_session_and_invoke_replay_round_trip(tmp_path: Path) -> None:
    log = ActivityLog.open(tmp_path / "activity.jsonl")
    evidence = AttemptEvidenceStore(root=tmp_path / "attempt", attempt_id="attempt_a", run_id="r")
    bridge = InvokeActivityBridge(activity=log, evidence_store=evidence)
    binding = _binding()
    ticket = _ticket()

    assert bridge.turn_of(binding, ticket) == 3
    bridge.log_session(binding, None)
    bridge.log_session(binding, None)
    assert len(log.records_for(kind="session", request_id=binding.session_id)) == 1

    handle = evidence.begin_invocation(
        profile_id="solver", executor_kind="scripted", model="m", surface="agent"
    )
    bridge.log_invoke_inflight(binding, ticket, handle)
    assert bridge.invoke_is_inflight(ticket.request_id) is True
    assert bridge.invoke_is_replayable(ticket.request_id) is False

    bridge.settle_invoke(
        binding,
        ticket,
        handle,
        {"ok": True, "error": None, "model": "m", "text": "done", "tool_calls": []},
    )
    assert bridge.invoke_is_inflight(ticket.request_id) is False
    assert bridge.invoke_is_replayable(ticket.request_id) is True

    reopened: list[str] = []
    replayed, fatal = bridge.replay_completed_invoke(
        session_id=binding.session_id,
        prompt="hello",
        tools=None,
        messages=None,
        request_id=ticket.request_id,
        remaining_after=2,
        on_reopen_handle=lambda _sid, h: reopened.append(h.invocation_id),
    )
    assert fatal is None
    assert replayed is not None
    assert replayed["ok"] is True
    assert replayed["text"] == "done"
    assert replayed["remaining_after"] == 2
    assert reopened == [handle.invocation_id]

    mismatch, fatal_err = bridge.replay_completed_invoke(
        session_id=binding.session_id,
        prompt="changed",
        tools=None,
        messages=None,
        request_id=ticket.request_id,
        remaining_after=2,
        on_reopen_handle=lambda _sid, _h: None,
    )
    assert fatal_err == "session_alignment_mismatch"
    assert mismatch == {"ok": False, "error": "session_alignment_mismatch"}


def test_fatal_completed_invoke_is_not_replayable(tmp_path: Path) -> None:
    log = ActivityLog.open(tmp_path / "activity.jsonl")
    bridge = InvokeActivityBridge(activity=log)
    binding = _binding()
    ticket = _ticket(request_id="req_fatal")
    bridge.log_invoke_inflight(binding, ticket, None)
    bridge.settle_invoke(
        binding,
        ticket,
        None,
        {"ok": False, "error": "ModelConfigError:403", "text": "", "tool_calls": []},
        fatal_invoke=("ModelConfigError", "ModelConfigError:403"),
    )
    assert bridge.invoke_is_replayable("req_fatal") is False


def test_observation_logging_and_replay_are_idempotent(tmp_path: Path) -> None:
    log = ActivityLog.open(tmp_path / "activity.jsonl")
    bridge = InvokeActivityBridge(activity=log, elapsed_ms_provider=lambda: 12.5)
    assert bridge.replay_observation("s1", "tc_1") is None

    bridge.log_observation(
        "s1",
        "tc_1",
        content='{"ok": true}',
        function_name="lookup",
        error=False,
        raw_output={"ok": True},
        last_invocation_id=None,
    )
    bridge.log_observation(
        "s1",
        "tc_1",
        content='{"ok": true}',
        function_name="lookup",
        error=False,
        raw_output={"ok": True},
        last_invocation_id=None,
    )
    assert len(log.records_for(kind="tool_call", request_id="obs_s1_tc_1")) == 2
    assert bridge.replay_observation("s1", "tc_1") == {
        "ok": True,
        "tool_call_id": "tc_1",
        "replayed": True,
    }
