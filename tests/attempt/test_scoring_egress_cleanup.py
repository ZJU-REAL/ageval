"""A named scoring box whose cutover fails must still be reclaimed.

Cleanup walks ``started_evaluate_names``, so the name has to be registered as
soon as the container exists — not after the egress restriction is applied.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from ageval.attempt.phases import cleanup, evaluate
from ageval.environments.protocol import EnvironmentFailure


class _ScoringBox:
    """Starts fine, then fails its own egress cutover."""

    kind = "docker"

    def __init__(self, *, cut_fails: bool) -> None:
        self.started = False
        self.stopped = False
        self.start_calls = 0
        self.exec_calls: list[Any] = []
        self._cut_fails = cut_fails

    async def preflight(self) -> None:
        return None

    async def start(self, *, force_build: bool = False) -> None:
        del force_build
        self.started = True
        self.start_calls += 1

    async def cut_over_egress(self) -> None:
        if self._cut_fails:
            raise EnvironmentFailure("environment_egress_failed", "readiness check failed")

    async def exec(self, command, **kwargs):
        self.exec_calls.append(command)
        from ageval.environments.protocol import ExecResult

        return ExecResult(exit_code=0, stdout="", stderr="")

    async def stop(self, *, delete: bool) -> None:
        del delete
        self.stopped = True


def _ctx(box: _ScoringBox) -> Any:
    facts: list[tuple[str, dict[str, Any]]] = []
    return SimpleNamespace(
        phase="evaluate",
        suspended=False,
        keep_workspace=False,
        evaluate_host=None,
        evaluate_hosts={"judge": box},
        started_evaluate_names=set(),
        ready_evaluate_names=set(),
        host=SimpleNamespace(stop=_noop_stop, kind="docker"),
        lock=SimpleNamespace(
            force_build=False,
            resolved_references={"evaluation_environments": {"judge": {}}},
        ),
        facts=facts,
        record_fact=lambda name, detail: facts.append((name, detail)),
        facts_as_list=lambda: [],
        bindings=SimpleNamespace(winners={}, chain=lambda _slot: []),
        services=SimpleNamespace(register=lambda *a, **k: None),
    )


async def _noop_stop(*, delete: bool) -> None:
    del delete


@pytest.mark.asyncio
async def test_failed_scoring_cutover_is_registered_for_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = _ScoringBox(cut_fails=True)
    ctx = _ctx(box)
    monkeypatch.setattr(evaluate, "_materialize_on_host", _noop_materialize)

    with pytest.raises(EnvironmentFailure, match="readiness check failed"):
        await evaluate.ensure_named_host(ctx, "judge")

    assert box.started is True
    # The container exists, so cleanup must already know about it.
    assert "judge" in ctx.started_evaluate_names

    await cleanup.run(ctx)
    assert box.stopped is True


@pytest.mark.asyncio
async def test_successful_scoring_cutover_still_registers_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = _ScoringBox(cut_fails=False)
    ctx = _ctx(box)
    monkeypatch.setattr(evaluate, "_materialize_on_host", _noop_materialize)

    await evaluate.ensure_named_host(ctx, "judge")
    assert ctx.started_evaluate_names == {"judge"}
    assert ctx.ready_evaluate_names == {"judge"}

    await cleanup.run(ctx)
    assert box.stopped is True


@pytest.mark.asyncio
async def test_second_ensure_after_cutover_failure_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed first cutover must not hand back a cached, still-bridged box."""
    box = _ScoringBox(cut_fails=True)
    ctx = _ctx(box)
    monkeypatch.setattr(evaluate, "_materialize_on_host", _noop_materialize)

    with pytest.raises(EnvironmentFailure, match="readiness check failed"):
        await evaluate.ensure_named_host(ctx, "judge")
    assert "judge" in ctx.started_evaluate_names
    assert "judge" not in ctx.ready_evaluate_names

    # Second call: explicitly refused, not silently returned, and not re-started.
    with pytest.raises(EnvironmentFailure, match="failed to become ready"):
        await evaluate.ensure_named_host(ctx, "judge")
    assert box.start_calls == 1
    assert box.exec_calls == []

    # A session binder goes through the same gate.
    with pytest.raises(EnvironmentFailure, match="failed to become ready"):
        await evaluate.bind_named_environment(ctx, "judge")

    await cleanup.run(ctx)
    assert box.stopped is True


@pytest.mark.asyncio
async def test_materialize_failure_leaves_box_unready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = _ScoringBox(cut_fails=False)
    ctx = _ctx(box)

    async def bad_materialize(*_a: Any, **_k: Any) -> None:
        raise EnvironmentFailure("environment_collect_failed", "materialize failed")

    monkeypatch.setattr(evaluate, "_materialize_on_host", bad_materialize)
    with pytest.raises(EnvironmentFailure, match="materialize failed"):
        await evaluate.ensure_named_host(ctx, "judge")
    assert "judge" in ctx.started_evaluate_names
    assert "judge" not in ctx.ready_evaluate_names

    with pytest.raises(EnvironmentFailure, match="failed to become ready"):
        await evaluate.ensure_named_host(ctx, "judge")
    await cleanup.run(ctx)
    assert box.stopped is True


@pytest.mark.asyncio
async def test_rpc_exec_after_cutover_failure_refuses_without_executing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exec RPC must surface an error and run no command on the unready box."""
    from ageval.runtime import task_launch

    box = _ScoringBox(cut_fails=True)
    ctx = _ctx(box)
    monkeypatch.setattr(evaluate, "_materialize_on_host", _noop_materialize)
    with pytest.raises(EnvironmentFailure):
        await evaluate.ensure_named_host(ctx, "judge")

    frame = {"id": "r1", "environment": "judge", "argv": ["echo", "hi"]}
    reply = await task_launch._handle_eval_exec(ctx, frame)
    assert reply["op"] == "exec_result"
    assert reply.get("error"), reply
    assert "failed to become ready" in str(reply["error"])
    assert box.exec_calls == []

    await cleanup.run(ctx)
    assert box.stopped is True


async def _noop_materialize(*_args: Any, **_kwargs: Any) -> None:
    return None
