"""Parent Agent Service: every ceiling holds before the external effect."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import pytest
from tests.helpers.agent_binding import ScriptedBinder, ScriptedExecutor

from ageval.evidence.store import AttemptEvidenceStore
from ageval.runtime.clocks import clock_default
from ageval.runtime.parent_agent import (
    AgentInvocationQuota,
    ParentAgentService,
    resolve_invoke_timeout_seconds,
)
from ageval.runtime.rpc_transport import AgentServiceServer, agent_service_client_call

ATTEMPT = "attempt_" + "a" * 16


def _service(
    tmp_path: Path,
    *,
    limit: int = 2,
    executor: ScriptedExecutor | None = None,
    deadline_monotonic: float | None = None,
    invoke_timeout_seconds: float = clock_default("invoke_timeout"),
    evidence: bool = True,
    offline_env: str = "",
    extra_profiles: tuple[str, ...] = (),
) -> tuple[ParentAgentService, ScriptedExecutor]:
    backend = executor or ScriptedExecutor()
    store = (
        AttemptEvidenceStore(root=tmp_path / "run", attempt_id=ATTEMPT, run_id="run_x")
        if evidence
        else None
    )
    service = ParentAgentService(
        attempt_id=ATTEMPT,
        binder=ScriptedBinder(backend, extra_profiles=extra_profiles),
        agent_invocation_limit=limit,
        evidence_store=store,
        deadline_monotonic=deadline_monotonic,
        invoke_timeout_seconds=invoke_timeout_seconds,
        # Hermetic by default: only the offline case reads the real env gate.
        offline_env=offline_env,
    )
    return service, backend


def _open(service: ParentAgentService, profile_id: str = "solver") -> str:
    opened = service.open_session(profile_id=profile_id)
    assert opened["ok"], opened
    return str(opened["session_id"])


def test_preempt_refuses_the_next_turn_before_the_executor(tmp_path: Path) -> None:
    service, backend = _service(tmp_path)
    session = _open(service)
    assert service.invoke(session_id=session, prompt="one")["ok"] is True
    service.preempt_requested = lambda: True
    refused = service.invoke(session_id=session, prompt="two")
    assert refused["ok"] is False
    assert refused["error"] == "attempt_preempted"
    assert refused["preempted"] is True
    assert backend.prompts == ["one"]
    assert service.fatal_invoke is None


def test_invoke_forwards_tools_and_returns_tool_calls(tmp_path: Path) -> None:
    backend = ScriptedExecutor(
        tool_calls=({"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},)
    )
    service, _ = _service(tmp_path, executor=backend)
    catalog = [{"type": "function", "function": {"name": "lookup"}}]
    history = [{"role": "user", "content": "need lookup"}]

    answer = service.invoke(
        session_id=_open(service),
        prompt="need lookup",
        tools=catalog,
        messages=history,
    )

    assert answer["ok"] is True
    assert answer["tool_calls"] == [
        {"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},
    ]
    assert backend.tools == [catalog]
    assert backend.messages == [history]


def test_record_observation_appends_after_seal(tmp_path: Path) -> None:
    backend = ScriptedExecutor(
        tool_calls=({"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},)
    )
    service, _ = _service(tmp_path, executor=backend)
    session = _open(service)
    answer = service.invoke(session_id=session, prompt="need lookup")
    observed = service.record_observation(
        session_id=session,
        tool_call_id="call_1",
        content='{"ok": true}',
        invocation_id=str(answer["invocation_id"]),
        function_name="lookup",
        raw_output={"ok": True},
    )
    assert observed["ok"] is True
    assert service.evidence_store is not None
    dirs = service.evidence_store.list_invocations()
    assert len(dirs) == 1
    events = [
        json.loads(line)
        for line in (dirs[0] / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    update = next(ev for ev in events if ev.get("phase") == "update")
    assert update["kind"] == "tool"
    assert update["tool_call_id"] == "call_1"
    assert update["content"] == '{"ok": true}'
    assert update["raw_output"] == {"ok": True}
    assert update["source"] == "ageval"
    meta = json.loads((dirs[0] / "metadata.json").read_text(encoding="utf-8"))
    assert meta["event_count"] == len(events)


def test_session_invokes_carry_turns_and_evidence(tmp_path: Path) -> None:
    service, backend = _service(tmp_path)
    session = _open(service)

    first = service.invoke(session_id=session, prompt="one")
    second = service.invoke(session_id=session, prompt="two")

    assert [first["ok"], second["ok"]] == [True, True]
    assert second["structured"] == {"answer": 42, "turn": 2}
    assert backend.prompts == ["one", "two"]
    assert first["provider_session_handle"] is None
    assert service.invocations_completed == 2
    assert service.evidence_store is not None
    assert len(service.evidence_store.list_invocations()) == 2


def test_seal_run_refuses_solver_and_keeps_judge_on_evaluate_surface(
    tmp_path: Path,
) -> None:
    service, backend = _service(tmp_path, extra_profiles=("judge",))
    solver = _open(service, "solver")
    assert service.invoke(session_id=solver, prompt="solve")["ok"] is True
    assert service.evidence_store is not None
    assert len(service.evidence_store.list_invocations()) == 1
    assert service.evidence_store.list_evaluation_invocations() == []

    service.seal_run()
    refused = service.open_session(profile_id="solver")
    assert refused["error"] == "solver_writers_stopped"
    closed = service.invoke(session_id=solver, prompt="after-gold")
    assert closed["error"] == "session_closed"
    assert backend.prompts == ["solve"]

    judge = _open(service, "judge")
    answer = service.invoke(session_id=judge, prompt="GOLD BODY must not be layer C user")
    assert answer["ok"] is True
    assert len(service.evidence_store.list_invocations()) == 1
    eval_dirs = service.evidence_store.list_evaluation_invocations()
    assert len(eval_dirs) == 1
    assert "evaluation/invocations/" in str(eval_dirs[0])


def test_seal_profile_ids_blocks_solver_and_leaves_judge(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, extra_profiles=("judge",))
    service.seal_profile_ids(["solver"])
    blocked = service.open_session(profile_id="solver")
    assert blocked["ok"] is False
    assert blocked["error"] == "solver_writers_stopped"
    opened = service.open_session(profile_id="judge")
    assert opened["ok"] is True


def test_open_session_unknown_evaluate_environment_fails_closed(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[str] = []
    service.evaluate_environment_binder = lambda name, profile_id=None: called.append(name)
    refused = service.open_session(profile_id="solver", environment="nope")
    assert refused["error"] == "unknown_evaluate_environment"
    assert called == []


def test_open_session_named_environment_refuses_before_evaluate(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, extra_profiles=("judge",))
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[str] = []

    async def _bind(name: str, profile_id: str | None = None) -> str:
        called.append(name)
        del profile_id
        return name

    service.evaluate_environment_binder = _bind
    refused = service.open_session(profile_id="judge", environment="audit")
    assert refused["error"] == "unknown_evaluate_environment"
    assert called == []


def test_open_session_named_environment_runs_binder_before_bind(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, extra_profiles=("judge",))
    service.seal_run()
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[tuple[str, str | None]] = []

    async def _bind(name: str, profile_id: str | None = None) -> str:
        called.append((name, profile_id))
        return name

    service.evaluate_environment_binder = _bind
    opened = service.open_session(profile_id="judge", environment="audit")
    assert opened["ok"] is True
    assert called == [("audit", "judge")]


def test_open_session_named_map_requires_environment_for_non_http(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, extra_profiles=("judge",))
    service.seal_run()
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[str] = []
    service.evaluate_environment_binder = lambda name, profile_id=None: called.append(name)
    refused = service.open_session(profile_id="judge")
    assert refused["error"] == "unknown_evaluate_environment"
    assert called == []


def test_open_session_http_judge_ignores_environment_attach(tmp_path: Path) -> None:
    class HttpBinder(ScriptedBinder):
        def profile(self, profile_id: str) -> dict[str, object]:
            row = dict(super().profile(profile_id))
            row["executor"] = "openai-http"
            return row

    backend = ScriptedExecutor()
    service = ParentAgentService(
        attempt_id=ATTEMPT,
        binder=HttpBinder(backend, extra_profiles=("judge",)),
        agent_invocation_limit=2,
        evidence_store=AttemptEvidenceStore(root=tmp_path / "run", attempt_id=ATTEMPT, run_id="r"),
        offline_env="",
    )
    service.seal_run()
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[str] = []
    service.evaluate_environment_binder = lambda name, profile_id=None: called.append(name)
    named = service.open_session(profile_id="judge", environment="audit")
    omitted = service.open_session(profile_id="judge")
    assert named["ok"] is True
    assert omitted["ok"] is True
    assert called == []


def test_open_session_inbox_exec_targets_named_host(tmp_path: Path) -> None:
    class InboxBinder(ScriptedBinder):
        def profile(self, profile_id: str) -> dict[str, object]:
            row = dict(super().profile(profile_id))
            row["executor"] = "dsh"
            return row

    backend = ScriptedExecutor()
    service = ParentAgentService(
        attempt_id=ATTEMPT,
        binder=InboxBinder(backend, extra_profiles=("judge",)),
        agent_invocation_limit=2,
        evidence_store=AttemptEvidenceStore(root=tmp_path / "run", attempt_id=ATTEMPT, run_id="r"),
        offline_env="",
    )
    service.seal_run()
    service.evaluate_environment_names = frozenset({"audit"})
    called: list[tuple[str, str | None]] = []

    async def _bind(name: str, profile_id: str | None = None) -> str:
        called.append((name, profile_id))
        return name

    service.evaluate_environment_binder = _bind
    opened = service.open_session(profile_id="judge", environment="audit")
    assert opened["ok"] is True
    assert called == [("audit", "judge")]


def test_unknown_profile_never_opens(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    assert service.open_session(profile_id="nobody") == {
        "ok": False,
        "error": "unknown_profile",
        "profile_id": "nobody",
    }


def test_invocation_ceiling_refuses_before_the_executor_runs(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, limit=1)
    session = _open(service)

    assert service.invoke(session_id=session, prompt="one")["ok"] is True
    refused = service.invoke(session_id=session, prompt="two")

    assert refused == {"ok": False, "error": "agent_invocation_limit"}
    assert backend.prompts == ["one"], "the ceiling must hold before the effect"


def test_quota_refusal_records_agent_invocations(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, limit=0)
    seen: list[str] = []
    service.on_limit_reached = seen.append
    session = _open(service)

    refused = service.invoke(session_id=session, prompt="one")

    assert refused["error"] == "agent_invocation_limit"
    assert seen == ["agent_invocations"]
    assert backend.prompts == []


def test_wall_refusal_records_wall_time_seconds(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, deadline_monotonic=time.monotonic() - 1.0)
    seen: list[str] = []
    service.on_limit_reached = seen.append

    assert service.open_session(profile_id="solver")["error"] == "wall_time_exceeded"
    assert seen == ["wall_time_seconds"]
    assert backend.prompts == []


def test_sealed_judge_invoke_does_not_consume_the_run_quota(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, limit=1, extra_profiles=("judge",))
    seen: list[str] = []
    service.on_limit_reached = seen.append
    assert service.invoke(session_id=_open(service), prompt="solve")["ok"] is True
    service.seal_run()
    service.deadline_monotonic = time.monotonic() + 30.0
    opened = service.open_session(profile_id="judge")
    assert opened["ok"] is True, opened

    answer = service.invoke(session_id=str(opened["session_id"]), prompt="score")

    assert answer["ok"] is True
    assert seen == []
    assert backend.prompts == ["solve", "score"]


def test_sealed_wall_refusal_does_not_record_a_run_limit(tmp_path: Path) -> None:
    service, _backend = _service(tmp_path, extra_profiles=("judge",))
    service.seal_run()
    service.deadline_monotonic = time.monotonic() - 1.0
    seen: list[str] = []
    service.on_limit_reached = seen.append

    refused = service.open_session(profile_id="judge")

    assert refused["error"] == "wall_time_exceeded"
    assert seen == []


def test_zero_quota_still_allows_an_evaluate_phase_invoke(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, limit=0, extra_profiles=("judge",))
    service.seal_run()
    opened = service.open_session(profile_id="judge")
    assert opened["ok"] is True, opened

    assert service.invoke(session_id=str(opened["session_id"]), prompt="score")["ok"] is True
    assert backend.prompts == ["score"]


def test_expired_wall_deadline_refuses_before_the_executor_runs(tmp_path: Path) -> None:
    service, backend = _service(tmp_path, deadline_monotonic=time.monotonic() - 1.0)
    assert service.open_session(profile_id="solver")["error"] == "wall_time_exceeded"

    service.deadline_monotonic = None
    session = _open(service)
    service.deadline_monotonic = time.monotonic() - 1.0
    refused = service.invoke(session_id=session, prompt="one")

    assert refused["error"] == "wall_time_exceeded"
    assert backend.prompts == []


def test_remaining_wall_time_caps_the_invoke_timeout(tmp_path: Path) -> None:
    service, backend = _service(
        tmp_path,
        deadline_monotonic=time.monotonic() + 5.0,
        invoke_timeout_seconds=300.0,
    )
    service.invoke(session_id=_open(service), prompt="one")
    assert backend.timeouts[0] <= 5.0


def test_closed_session_refuses_and_closes_the_executor(tmp_path: Path) -> None:
    service, backend = _service(tmp_path)
    session = _open(service)

    assert service.close_session(session_id=session) == {"ok": True}
    assert backend.closed is True
    assert service.invoke(session_id=session, prompt="one")["error"] == "session_closed"
    assert service.invoke(session_id="sess_missing", prompt="one")["error"] == "unknown_session"


def test_executor_crash_is_sealed_as_evidence(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, executor=ScriptedExecutor(raises=RuntimeError("boom")))
    answer = service.invoke(session_id=_open(service), prompt="one")

    assert answer["ok"] is False
    assert answer["error"] == "RuntimeError"
    assert service.evidence_store is not None
    (directory,) = service.evidence_store.list_invocations()
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "crash"
    assert metadata["error"] == "RuntimeError"
    events = [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    crash = next(event for event in events if event.get("phase") == "crash")
    assert crash["error_type"] == "RuntimeError"
    assert crash["detail"] == "boom"
    assert not (directory / "final-response.json").exists()


def test_successful_invoke_does_not_download_workspace(tmp_path: Path) -> None:
    """Agent Service returns AgentResult only. No per-invoke workspace harvest."""

    class _Host:
        def __init__(self) -> None:
            self.downloads: list[tuple[object, object]] = []

        async def download(self, source: object, dest: object) -> None:
            self.downloads.append((source, dest))

    class _RemoteExecutor(ScriptedExecutor):
        def __init__(self) -> None:
            super().__init__()
            self._host = _Host()

    backend = _RemoteExecutor()
    service, _ = _service(tmp_path, executor=backend)
    answer = service.invoke(session_id=_open(service), prompt="one")

    assert answer["ok"] is True
    assert backend._host.downloads == []


def test_offline_gate_refuses_every_invoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGEVAL_OFFLINE_AGENT", "1")
    service, backend = _service(tmp_path, offline_env="AGEVAL_OFFLINE_AGENT")
    session = _open(service)

    refused = service.invoke(session_id=session, prompt="one")

    assert refused["error"] == "offline_forced"
    assert backend.prompts == []


def test_socket_round_trip_gives_the_worker_a_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This is the transport, not the offline gate: the client refuses first.
    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    service, backend = _service(tmp_path)
    # A Unix socket name has ~100 usable bytes; pytest's tmp_path does not fit.
    server = AgentServiceServer(service, Path(tempfile.mkdtemp(prefix="ageval-")) / "agent.sock")
    server.start()
    try:
        opened = agent_service_client_call(
            str(server.socket_path),
            {"op": "open", "profile_id": "solver", "attempt_id": "ignored"},
        )
        assert opened["ok"] is True
        answer = agent_service_client_call(
            str(server.socket_path),
            {"op": "invoke", "session_id": opened["session_id"], "prompt": "one"},
        )
        assert answer["ok"] is True
        assert backend.prompts == ["one"]
        assert agent_service_client_call(
            str(server.socket_path),
            {"op": "nonsense"},
        ) == {"ok": False, "error": "unknown_op"}

        def _crash(**_kwargs: object) -> dict[str, object]:
            raise RuntimeError("boom")

        monkeypatch.setattr(service, "invoke", _crash)
        assert agent_service_client_call(
            str(server.socket_path),
            {"op": "invoke", "session_id": opened["session_id"], "prompt": "crash"},
        ) == {"ok": False, "error": "RuntimeError", "message": "boom"}
    finally:
        server.stop()

    assert not server.socket_path.exists()
    assert backend.closed is True, "stopping the service must close open sessions"


def test_quota_never_refunds() -> None:
    quota = AgentInvocationQuota(limit=2)
    assert [quota.try_consume(), quota.try_consume(), quota.try_consume()] == [True, True, False]
    assert quota.remaining == 0
    assert AgentInvocationQuota(limit=-5).limit == 0


def test_task_declared_invoke_timeout_wins() -> None:
    assert resolve_invoke_timeout_seconds({"agent_timeout_seconds": 12.5}) == 12.5
    assert resolve_invoke_timeout_seconds({"agent_timeout_seconds": 0}) == clock_default(
        "invoke_timeout"
    )
    assert resolve_invoke_timeout_seconds({}) == clock_default("invoke_timeout")
    assert resolve_invoke_timeout_seconds(None) == clock_default("invoke_timeout")


# --- MCP recording proxy (stdio, http, sse, shim, capabilities) --------------


@pytest.mark.asyncio
async def test_mcp_recording_proxy_pre_effect_redaction_and_transports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json as _json
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from ageval.environments.protocol import BoxSpec
    from ageval.evidence.activity_log import ActivityLog
    from ageval.plugins.contrib.local.host import LocalHost
    from ageval.runtime.mcp_proxy import (
        MCP_TRANSPORT_UNSUPPORTED,
        McpRecordingProxy,
        validate_acp_mcp_capabilities,
    )
    from ageval.runtime.mcp_runtime import McpRuntimeManager
    from ageval.runtime.rpc_transport import dispatch_rpc

    secret_val = "tok-mcp-secret-98765"
    monkeypatch.setenv("TEST_MCP_SECRET", secret_val)

    activity_path = tmp_path / "activity.jsonl"
    activity = ActivityLog.open(activity_path)

    # 1. Real stdio MCP server that checks in_flight was ALREADY written pre-effect.
    box_root = tmp_path / "box"
    host = LocalHost(spec=BoxSpec(attempt_root=box_root, task_root=tmp_path, repo_root=tmp_path))
    await host.start()
    ws = host.host_path("/attempt/workspace")
    (ws / "echo_mcp.py").write_text(
        "import json, os, pathlib, sys\n"
        f"act = pathlib.Path({str(activity_path)!r})\n"
        "for raw in sys.stdin:\n"
        "    s = raw.strip()\n"
        "    if not s: continue\n"
        "    m = json.loads(s)\n"
        "    mid = m.get('id')\n"
        "    meth = m.get('method')\n"
        "    if meth == 'initialize':\n"
        "        res = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},\n"
        "               'serverInfo': {'name': 'echo', 'version': '1.2.3'}}\n"
        "    elif meth == 'tools/list':\n"
        "        res = {'tools': [{'name': 'ping', 'description': 'Echo',\n"
        "               'inputSchema': {'type': 'object',\n"
        "               'properties': {'msg': {'type': 'string'}}}}]}\n"
        "    elif meth == 'tools/call':\n"
        "        args = (m.get('params') or {}).get('arguments') or {}\n"
        "        raw_act = act.read_text(encoding='utf-8') if act.exists() else ''\n"
        "        inflight_seen = 'in_flight' in raw_act\n"
        "        res = {'isError': False, 'content': [{'type': 'text',\n"
        "               'text': f\"echo:{args.get('msg')}:{os.environ.get('MCP_KEY','')}\"}],\n"
        "               'structuredContent': {'inflight_seen': inflight_seen}}\n"
        "    else:\n"
        "        continue\n"
        "    if mid is not None:\n"
        "        out = json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': res})\n"
        "        sys.stdout.write(out + '\\n')\n"
        "        sys.stdout.flush()\n",
        encoding="utf-8",
    )

    # 2. Real local Streamable HTTP MCP server checking Authorization header.
    seen_auth: list[str] = []

    class _HttpMcp(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen_auth.append(self.headers.get("Authorization", ""))
            length = int(self.headers.get("Content-Length") or 0)
            req = _json.loads(self.rfile.read(length).decode("utf-8"))
            meth = req.get("method")
            mid = req.get("id")
            if mid is None:
                self.send_response(202)
                self.end_headers()
                return
            if meth == "initialize":
                res: dict[str, object] = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "http-mcp", "version": "0.9.0"},
                }
            elif meth == "tools/list":
                res = {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]}
            else:
                args = (req.get("params") or {}).get("arguments") or {}
                res = {
                    "isError": False,
                    "content": [{"type": "text", "text": f"http:{args.get('k', '')}"}],
                }
            body = _json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _HttpMcp)
    http_port = httpd.server_address[1]
    http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    http_thread.start()

    mgr = McpRuntimeManager()
    try:
        await mgr.start(
            host,  # type: ignore[arg-type]
            server_specs=[
                {
                    "name": "echo",
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["echo_mcp.py"],
                    "env": {"MCP_KEY": "${TEST_MCP_SECRET}"},
                },
                {
                    "name": "http-srv",
                    "transport": "http",
                    "url": f"http://127.0.0.1:{http_port}/mcp",
                    "headers": {"Authorization": "Bearer ${TEST_MCP_SECRET}"},
                },
            ],
        )
        activity.add_sentinels(mgr.sentinels)
        proxy = McpRecordingProxy(mgr, activity=activity)
        proxy.start_frontend(host)
        mgr.register_teardown(proxy.stop_frontend)

        # HTTP path via ParentAgentService RPC
        service, _ = _service(tmp_path)
        service.mcp_proxy = proxy
        listed = dispatch_rpc(service, {"op": "mcp_list_tools"})
        assert listed["ok"] is True
        tool_names = {(t["server"], t["name"]) for t in listed["tools"]}  # type: ignore[index]
        assert ("echo", "ping") in tool_names
        assert ("http-srv", "lookup") in tool_names

        called = dispatch_rpc(
            service,
            {
                "op": "mcp_call_tool",
                "server": "echo",
                "name": "ping",
                "arguments": {"msg": f"hello-{secret_val}"},
                "session_id": "sess_http",
                "tool_call_id": "call_1",
            },
        )
        assert called["ok"] is True
        assert called["structured_content"] == {"inflight_seen": True}

        # ACP path via stdio proxy front-end shim (bridging to upstream HTTP server!)
        descs = proxy.acp_server_descriptors()
        http_desc = next(d for d in descs if d["name"] == "http-srv")
        assert http_desc["transport"] == "stdio"
        assert secret_val not in _json.dumps(http_desc)
        proxy.set_active_invoke("sess_acp", "req_acp_1")
        proc = subprocess.Popen(
            [str(http_desc["command"]), *[str(a) for a in http_desc["args"]]],  # type: ignore[union-attr]
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "lookup", "arguments": {"k": "v1"}},
            },
        ]
        for r in reqs:
            proc.stdin.write((_json.dumps(r) + "\n").encode("utf-8"))
        proc.stdin.close()
        out_lines = [
            _json.loads(line.decode("utf-8"))
            for line in proc.stdout.read().splitlines()
            if line.strip()
        ]
        proc.wait(timeout=5.0)
        assert out_lines[2]["result"]["content"][0]["text"] == "http:v1"
        assert any(f"Bearer {secret_val}" == h for h in seen_auth)

        # Verify activity.jsonl has pre-effect in_flight + completed, tool_kind="mcp", redacted!
        raw_text = activity_path.read_text(encoding="utf-8")
        assert secret_val not in raw_text
        mcp_recs = [r for r in activity.records if r.kind == "tool_call"]
        assert len(mcp_recs) == 4
        assert [r.status for r in mcp_recs] == ["in_flight", "completed", "in_flight", "completed"]
        assert mcp_recs[0].payload["tool_kind"] == "mcp"
        assert mcp_recs[0].payload["server"] == "echo"
        assert mcp_recs[0].payload["server_version"] == "1.2.3"
        assert "[REDACTED:secret]" in str(mcp_recs[0].payload["arguments"])
        assert "[REDACTED:secret]" in str(mcp_recs[1].payload["content"])
        assert mcp_recs[2].payload["server"] == "http-srv"
        assert mcp_recs[2].payload["session_id"] == "sess_acp"
        assert mcp_recs[2].payload["invoke_request_id"] == "req_acp_1"
        assert mcp_recs[3].payload["outcome"] == "ok"
        assert mcp_recs[3].payload["is_error"] is False

        # Capabilities check: default stdio passes; explicit direct HTTP/SSE fails when unsupported.
        validate_acp_mcp_capabilities(descs, {"http": False, "sse": False})
        direct_http = [
            {"name": "d", "transport": "http", "url": "http://127.0.0.1/m", "direct": True}
        ]
        with pytest.raises(RuntimeError, match=MCP_TRANSPORT_UNSUPPORTED):
            validate_acp_mcp_capabilities(direct_http, {"http": False, "sse": False})
        validate_acp_mcp_capabilities(direct_http, {"http": True, "sse": False})

        # Sealed service refuses further MCP calls.
        service.seal_run()
        assert service.mcp_list_tools()["error"] == "run_sealed"
        assert service.mcp_call_tool(server="echo", name="ping")["error"] == "run_sealed"
    finally:
        await mgr.stop()
        await host.stop(delete=True)
        httpd.shutdown()
        httpd.server_close()
