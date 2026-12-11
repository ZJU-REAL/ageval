"""Unit tests for SessionStore registry and lifecycle transitions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.helpers.agent_binding import ScriptedBinder, ScriptedExecutor

from ageval.evidence.store import AttemptEvidenceStore
from ageval.runtime.session_store import SessionBinding, SessionStore


def _store(
    *,
    executor: ScriptedExecutor | None = None,
    extra_profiles: tuple[str, ...] = (),
) -> tuple[SessionStore, ScriptedExecutor]:
    backend = executor or ScriptedExecutor()
    store = SessionStore(
        attempt_id="attempt_a",
        binder=ScriptedBinder(backend, extra_profiles=extra_profiles),
    )
    return store, backend


def test_open_session_assigns_ordinals_and_rolls_back_on_hook_failure() -> None:
    store, _ = _store()
    created: list[str] = []

    first = store.open_session(
        profile_id="solver",
        actor_id=" worker-1 ",
        environment=None,
        drive_async=lambda x: x,
        run_chain=lambda _b, _slot, val: val,
        on_session_created=lambda b, _env: created.append(b.session_id),
    )
    assert first["ok"] is True
    assert first["session_id"] == "sess_solver_worker-1_main_1"
    assert created == ["sess_solver_worker-1_main_1"]

    def _boom(_binding: SessionBinding, slot: str, val: Any) -> Any:
        if slot == "before_agent_open":
            raise RuntimeError("boom")
        return val

    failed = store.open_session(
        profile_id="solver",
        actor_id="worker-1",
        environment=None,
        drive_async=lambda x: x,
        run_chain=_boom,
    )
    assert failed["ok"] is False
    assert failed["error"] == "agent_open_hook_failed"
    assert store.open_session_ids() == ["sess_solver_worker-1_main_1"]


def test_finish_close_records_failures_fail_open() -> None:
    class _BrokenClose(ScriptedExecutor):
        def close(self) -> None:
            raise RuntimeError("closed")

    store, _ = _store(executor=_BrokenClose())
    opened = store.open_session(
        profile_id="solver",
        drive_async=lambda x: x,
        run_chain=lambda _b, _slot, val: val,
    )
    sid = str(opened["session_id"])
    binding = store.mark_closed(sid)
    assert binding is not None
    failures: list[tuple[str, str]] = []

    def _fail_chain(_b: SessionBinding, slot: str, val: Any) -> Any:
        if slot == "after_agent_close":
            raise ValueError("after")
        return val

    resp = store.finish_close(
        binding,
        run_chain=_fail_chain,
        on_close_failure=lambda slot, session_id, _exc: failures.append((slot, session_id)),
    )
    assert resp == {"ok": True}
    assert failures == [("executor.close", sid), ("after_agent_close", sid)]
    assert store.validate_before_effect(sid) == {"ok": False, "error": "session_closed"}


def test_cross_attempt_and_overlap_checks() -> None:
    class _ToggleConcurrent(ScriptedExecutor):
        concurrent_sessions = False

    backend = _ToggleConcurrent()
    store, _ = _store(executor=backend)
    opened_a = store.open_session(
        profile_id="solver", drive_async=lambda x: x, run_chain=lambda _b, _s, v: v
    )
    opened_b = store.open_session(
        profile_id="solver", drive_async=lambda x: x, run_chain=lambda _b, _s, v: v
    )
    sid_a = str(opened_a["session_id"])
    sid_b = str(opened_b["session_id"])
    binding_a = store.get(sid_a)
    assert binding_a is not None

    assert store.overlap_blocked(binding_a, []) is False
    assert store.overlap_blocked(binding_a, [sid_b]) is True
    backend.concurrent_sessions = True
    assert store.overlap_blocked(binding_a, [sid_b]) is False

    binding_a.attempt_id = "other_attempt"
    assert store.validate_before_effect(sid_a) == {"ok": False, "error": "cross_attempt_session"}


def test_resolve_handle_for_observation(tmp_path: Path) -> None:
    store, _ = _store()
    opened = store.open_session(
        profile_id="solver", drive_async=lambda x: x, run_chain=lambda _b, _s, v: v
    )
    sid = str(opened["session_id"])
    assert store.resolve_handle_for_observation("missing", None) == (None, "unknown_session")
    assert store.resolve_handle_for_observation(sid, None) == (None, "no_invocation")

    evidence = AttemptEvidenceStore(root=tmp_path / "run", attempt_id="attempt_a", run_id="r")
    handle = evidence.begin_invocation(
        profile_id="solver", executor_kind="scripted", model="m", surface="agent"
    )
    store.record_handle(sid, handle)
    assert store.resolve_handle_for_observation(sid, None) == (handle, None)
    assert store.resolve_handle_for_observation(sid, handle.invocation_id) == (handle, None)
    assert store.resolve_handle_for_observation(sid, "wrong_id") == (None, "invocation_mismatch")

    store.mark_closed(sid)
    assert store.resolve_handle_for_observation(sid, None) == (None, "session_closed")
