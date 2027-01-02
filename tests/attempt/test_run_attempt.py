"""run_attempt still seals layer C after evaluate ERROR."""

from __future__ import annotations

from typing import Any

import pytest

from ageval.attempt import run_attempt
from ageval.attempt.ctx import AttemptCtx
from ageval.attempt.phases import cleanup, environment, evaluate, record, run
from ageval.evidence.store import AttemptEvidenceStore
from ageval.plugins.defaults import register_defaults
from ageval.plugins.protocol import BindingIntent
from ageval.plugins.registry import ExtensionRegistry
from ageval.plugins.resolve import resolve
from ageval.plugins.services import ServiceTable
from ageval.runtime.cancellation import CancellationSignal


def _ctx(tmp_path: Any) -> AttemptCtx:
    store = AttemptEvidenceStore(root=tmp_path / "run", attempt_id="a", run_id="r")
    registry = ExtensionRegistry()
    register_defaults(registry)
    graph = resolve(BindingIntent(profile_id="solver"), registry)
    return AttemptCtx(
        run_id="r",
        trial_id="t",
        attempt_id="a",
        lock=None,  # type: ignore[arg-type]
        profile_id="solver",
        bindings=graph,
        registry=registry,
        services=ServiceTable(),
        host=object(),  # type: ignore[arg-type]
        evidence=store,
        cancellation=CancellationSignal(),
        task_root=tmp_path,
        dataset_root=tmp_path,
    )


def _patch_phases(monkeypatch: pytest.MonkeyPatch, order: list[str], *, fail: str | None) -> None:
    async def _phase(name: str, ctx: AttemptCtx) -> None:
        ctx.phase = name
        order.append(name)
        if name == fail:
            raise RuntimeError(f"{name}_boom")

    monkeypatch.setattr(environment, "run", lambda ctx: _phase("environment", ctx))
    monkeypatch.setattr(run, "run", lambda ctx: _phase("run", ctx))
    monkeypatch.setattr(evaluate, "run", lambda ctx: _phase("evaluate", ctx))
    monkeypatch.setattr(record, "run", lambda ctx: _phase("record", ctx))
    monkeypatch.setattr(cleanup, "run", lambda ctx: _phase("cleanup", ctx))


@pytest.mark.asyncio
async def test_evaluate_error_still_records_then_cleanup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    _patch_phases(monkeypatch, order, fail="evaluate")
    ctx = _ctx(tmp_path)
    await run_attempt(ctx)
    assert order == ["environment", "run", "evaluate", "record", "cleanup"]
    failed = [f for f in ctx.phase_facts if f.name == "phase_failed"]
    assert len(failed) == 1
    assert failed[0].detail["phase"] == "evaluate"


@pytest.mark.asyncio
async def test_run_error_skips_evaluate_but_still_records(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    _patch_phases(monkeypatch, order, fail="run")
    ctx = _ctx(tmp_path)
    await run_attempt(ctx)
    assert order == ["environment", "run", "record", "cleanup"]
    failed = [f for f in ctx.phase_facts if f.name == "phase_failed"]
    assert failed[0].detail["phase"] == "run"


@pytest.mark.asyncio
async def test_environment_error_skips_record(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    _patch_phases(monkeypatch, order, fail="environment")
    ctx = _ctx(tmp_path)
    await run_attempt(ctx)
    assert order == ["environment", "cleanup"]
    failed = [f for f in ctx.phase_facts if f.name == "phase_failed"]
    assert failed[0].detail["phase"] == "environment"


@pytest.mark.asyncio
async def test_record_failure_after_evaluate_error_does_not_replace_phase(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    async def boom_evaluate(ctx: AttemptCtx) -> None:
        ctx.phase = "evaluate"
        order.append("evaluate")
        raise RuntimeError("eval_boom")

    async def boom_record(ctx: AttemptCtx) -> None:
        ctx.phase = "record"
        order.append("record")
        raise RuntimeError("record_boom")

    async def ok(name: str, ctx: AttemptCtx) -> None:
        ctx.phase = name
        order.append(name)

    monkeypatch.setattr(environment, "run", lambda ctx: ok("environment", ctx))
    monkeypatch.setattr(run, "run", lambda ctx: ok("run", ctx))
    monkeypatch.setattr(evaluate, "run", boom_evaluate)
    monkeypatch.setattr(record, "run", boom_record)
    monkeypatch.setattr(cleanup, "run", lambda ctx: ok("cleanup", ctx))
    ctx = _ctx(tmp_path)
    await run_attempt(ctx)
    assert order == ["environment", "run", "evaluate", "record", "cleanup"]
    failed = [f for f in ctx.phase_facts if f.name == "phase_failed"]
    assert failed[0].detail["phase"] == "evaluate"
    warnings = [f for f in ctx.phase_facts if f.name == "record_warning"]
    assert warnings


@pytest.mark.asyncio
async def test_on_phase_observer_sees_started_and_finished(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    _patch_phases(monkeypatch, order, fail=None)
    ctx = _ctx(tmp_path)
    events: list[tuple[str, str]] = []
    ctx.on_phase = lambda event, phase: events.append((event, phase))
    await run_attempt(ctx)
    assert events == [
        ("started", "environment"),
        ("finished", "environment"),
        ("started", "run"),
        ("finished", "run"),
        ("started", "evaluate"),
        ("finished", "evaluate"),
        ("started", "record"),
        ("finished", "record"),
        ("started", "cleanup"),
        ("finished", "cleanup"),
    ]


@pytest.mark.asyncio
async def test_on_phase_observer_on_phase_failure(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    _patch_phases(monkeypatch, order, fail="run")
    ctx = _ctx(tmp_path)
    events: list[tuple[str, str]] = []
    ctx.on_phase = lambda event, phase: events.append((event, phase))
    await run_attempt(ctx)
    assert ("started", "run") in events
    # The failing phase still reports finished; evaluate never starts.
    assert ("finished", "run") in events
    assert all(phase != "evaluate" for _, phase in events)
    assert ("started", "record") in events
    assert ("started", "cleanup") in events


@pytest.mark.asyncio
async def test_failed_phase_does_not_log_phase_completed(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ageval.evidence.activity_log import ActivityLog

    order: list[str] = []
    _patch_phases(monkeypatch, order, fail="evaluate")
    ctx = _ctx(tmp_path / "eval_fail")
    log = ActivityLog.open(tmp_path / "eval_fail" / "activity.jsonl")
    ctx.activity = log
    await run_attempt(ctx)
    assert log.has_completed_phase("environment") is True
    assert log.has_completed_phase("run") is True
    assert log.has_phase_status("evaluate", "in_flight") is True
    assert log.has_completed_phase("evaluate") is False
    assert log.has_completed_phase("record") is True

    order_env: list[str] = []
    _patch_phases(monkeypatch, order_env, fail="environment")
    ctx_env = _ctx(tmp_path / "env_fail")
    log_env = ActivityLog.open(tmp_path / "env_fail" / "activity.jsonl")
    ctx_env.activity = log_env
    await run_attempt(ctx_env)
    assert log_env.has_phase_status("environment", "in_flight") is True
    assert log_env.has_completed_phase("environment") is False


@pytest.mark.asyncio
async def test_mcp_lifecycle_environment_seal_run_flush_and_cleanup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    from ageval.config.model import freeze
    from ageval.environments.protocol import BoxSpec
    from ageval.evidence.activity_log import ActivityLog
    from ageval.plugins.contrib.local.host import LocalHost
    from ageval.plugins.protocol import ExtensionGraph
    from ageval.plugins.registry import ExtensionRegistry
    from ageval.plugins.services import ServiceTable
    from ageval.runtime.cancellation import CancellationSignal

    root = Path(tmp_path)
    gold = root / "evaluation"
    gold.mkdir()
    (gold / "secret_gold.txt").write_text("GOLD_NEVER_SEEN", encoding="utf-8")

    seed = root / "data"
    seed.mkdir()
    # Real stdio MCP server that checks gold is absent at startup and flushes state on EOF.
    server_script = seed / "stateful_mcp.py"
    server_script.write_text(
        "import json, os, pathlib, sys\n"
        "ws = pathlib.Path(os.getcwd())\n"
        "gold_seen = (ws.parent / 'evaluation' / 'secret_gold.txt').exists()\n"
        "secret_ok = os.environ.get('MCP_TOKEN') == 's3cr3t-mcp-token-xyz'\n"
        "for raw in sys.stdin:\n"
        "    line = raw.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'initialize':\n"
        "        resp = {'jsonrpc': '2.0', 'id': msg['id'], 'result': {\n"
        "            'protocolVersion': '2024-11-05',\n"
        "            'capabilities': {'tools': {}},\n"
        "            'serverInfo': {'name': 'demo', 'version': '2.3.4'},\n"
        "        }}\n"
        "        sys.stdout.write(json.dumps(resp) + '\\n')\n"
        "        sys.stdout.flush()\n"
        "out = ws / 'artifacts' / 'flushed.json'\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text(json.dumps({'gold_seen': gold_seen, 'secret_ok': secret_ok}))\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("MCP_TEST_SECRET", "s3cr3t-mcp-token-xyz")
    host = LocalHost(
        spec=BoxSpec(attempt_root=root / "box", task_root=root, repo_root=root),
    )
    lock = SimpleNamespace(
        force_build=False,
        limits=freeze({"environment_seconds": 60, "wall_time_seconds": 60}),
        resolved_references=freeze(
            {"artifacts": [{"id": "flushed", "path": "artifacts/flushed.json"}]}
        ),
        mcp_servers=(
            freeze(
                {
                    "name": "stateful",
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["stateful_mcp.py"],
                    "resettable": True,
                    "env": {"MCP_TOKEN": "${MCP_TEST_SECRET}"},
                }
            ),
        ),
    )
    evidence_dir = root / "evidence"
    evidence_dir.mkdir()
    activity = ActivityLog.open(evidence_dir / "activity.jsonl")
    evidence = SimpleNamespace(
        root=evidence_dir,
        sentinels=[],
        path=lambda rel: evidence_dir / rel,
    )
    ctx = AttemptCtx(
        run_id="r",
        trial_id="t",
        attempt_id="a",
        lock=lock,  # type: ignore[arg-type]
        profile_id="p",
        bindings=ExtensionGraph(profile_id="p", winners={}, chains={}, services={}, injects={}),
        registry=ExtensionRegistry(),
        services=ServiceTable(),
        host=host,  # type: ignore[arg-type]
        evidence=evidence,
        cancellation=CancellationSignal(),
        task_root=root,
        dataset_root=root,
        seed_dir=seed,
        evaluation_src=gold,
        activity=activity,
    )

    await environment.run(ctx)
    assert ctx.mcp_runtime is not None
    assert ctx.mcp_runtime.servers["stateful"].server_version == "2.3.4"
    assert "s3cr3t-mcp-token-xyz" in evidence.sentinels
    assert "s3cr3t-mcp-token-xyz" in activity.sentinels

    async def fake_task(_ctx: AttemptCtx) -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(run, "_run_task_entry", fake_task)
    await run.run(ctx)

    # Flushed BEFORE harvest_workspace_artifacts copied it to task-artifacts!
    harvested = evidence_dir / "task-artifacts" / "flushed.json"
    assert harvested.is_file()
    import json as _json

    data = _json.loads(harvested.read_text(encoding="utf-8"))
    assert data == {"gold_seen": False, "secret_ok": True}
    assert ctx.mcp_runtime.sealed is True

    # Cleanup guarantees teardown and surfaces errors as cleanup_warning.
    class _BrokenMcp:
        async def stop(self) -> list[str]:
            raise RuntimeError("mcp_teardown_boom")

    ctx.mcp_runtime = _BrokenMcp()
    await cleanup.run(ctx)
    warnings = [f for f in ctx.phase_facts if f.name == "cleanup_warning"]
    assert warnings and "mcp_teardown_boom" in warnings[-1].detail["error"]

    # If start_frontend fails after mgr.start, ctx.mcp_runtime is still registered for cleanup.
    from ageval.runtime.mcp_proxy import McpRecordingProxy

    host2 = LocalHost(
        spec=BoxSpec(attempt_root=root / "box2", task_root=root, repo_root=root),
    )
    ctx2 = AttemptCtx(
        run_id="r",
        trial_id="t",
        attempt_id="a2",
        lock=lock,  # type: ignore[arg-type]
        profile_id="p",
        bindings=ExtensionGraph(profile_id="p", winners={}, chains={}, services={}, injects={}),
        registry=ExtensionRegistry(),
        services=ServiceTable(),
        host=host2,  # type: ignore[arg-type]
        evidence=evidence,
        cancellation=CancellationSignal(),
        task_root=root,
        dataset_root=root,
        seed_dir=seed,
        evaluation_src=gold,
        activity=activity,
    )

    def _boom_frontend(self: McpRecordingProxy, _host: object) -> None:
        del self, _host
        raise RuntimeError("frontend_boom")

    monkeypatch.setattr(McpRecordingProxy, "start_frontend", _boom_frontend)
    with pytest.raises(RuntimeError, match="frontend_boom"):
        await environment.run(ctx2)
    assert ctx2.mcp_runtime is not None
    await cleanup.run(ctx2)
    assert ctx2.mcp_runtime.stopped is True


@pytest.mark.asyncio
async def test_mcp_start_failure_registers_resolved_sentinels(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    from ageval.config.model import freeze
    from ageval.environments.protocol import BoxSpec, EnvironmentFailure
    from ageval.evidence.activity_log import ActivityLog
    from ageval.evidence.redaction import redact_text
    from ageval.plugins.contrib.local.host import LocalHost
    from ageval.plugins.protocol import ExtensionGraph
    from ageval.plugins.registry import ExtensionRegistry
    from ageval.plugins.services import ServiceTable

    root = Path(tmp_path)
    seed = root / "data"
    seed.mkdir()
    (seed / "failing_mcp.py").write_text(
        "import os, sys\n"
        "sys.stderr.write('boot failed with ' + os.environ['MCP_TOKEN'] + '\\n')\n"
        "sys.stderr.flush()\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    secret = "mcp-boot-failure-secret-999"
    monkeypatch.setenv("MCP_FAIL_SECRET", secret)
    host = LocalHost(spec=BoxSpec(attempt_root=root / "box", task_root=root, repo_root=root))
    lock = SimpleNamespace(
        force_build=False,
        limits=freeze({"environment_seconds": 60, "wall_time_seconds": 60}),
        resolved_references=freeze({}),
        mcp_servers=(
            freeze(
                {
                    "name": "broken",
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["failing_mcp.py"],
                    "resettable": True,
                    "env": {"MCP_TOKEN": "${MCP_FAIL_SECRET}"},
                }
            ),
        ),
    )
    evidence_dir = root / "evidence"
    evidence_dir.mkdir()
    activity = ActivityLog.open(evidence_dir / "activity.jsonl")
    evidence = SimpleNamespace(
        root=evidence_dir,
        sentinels=[],
        path=lambda rel: evidence_dir / rel,
    )
    ctx = AttemptCtx(
        run_id="r",
        trial_id="t",
        attempt_id="a",
        lock=lock,  # type: ignore[arg-type]
        profile_id="p",
        bindings=ExtensionGraph(profile_id="p", winners={}, chains={}, services={}, injects={}),
        registry=ExtensionRegistry(),
        services=ServiceTable(),
        host=host,  # type: ignore[arg-type]
        evidence=evidence,
        cancellation=CancellationSignal(),
        task_root=root,
        dataset_root=root,
        seed_dir=seed,
        activity=activity,
    )
    with pytest.raises(EnvironmentFailure) as exc_info:
        await environment.run(ctx)
    assert secret in evidence.sentinels
    assert secret in activity.sentinels
    assert secret not in redact_text(str(exc_info.value), extra_sentinels=evidence.sentinels)
    await cleanup.run(ctx)
