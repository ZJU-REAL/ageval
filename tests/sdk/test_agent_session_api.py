"""The SDK session surface: bounded turns, no authority, no invented success."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ageval_sdk import Agent, AgentSession


def test_session_rejects_profile_overrides() -> None:
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)

    async def _run() -> None:
        with pytest.raises(ValueError, match="override"):
            await session.invoke("hi", profile_id="other")

    asyncio.run(_run())


def test_session_forwards_tools_without_treating_them_as_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    async def _fake_call(payload: dict[str, object]) -> dict[str, object]:
        captured.append(payload)
        if payload.get("op") == "open":
            return {"ok": True, "session_id": "sess_test"}
        return {
            "ok": True,
            "text": "",
            "tool_calls": [
                {"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},
            ],
        }

    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    monkeypatch.setattr("ageval_sdk.agent._parent_call", _fake_call)
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)
    catalog = [{"type": "function", "function": {"name": "lookup"}}]
    history = [{"role": "user", "content": "hi"}]

    answer = asyncio.run(session.invoke("hi", tools=catalog, messages=history))

    assert answer["ok"] is True
    assert answer["tool_calls"] == [
        {"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},
    ]
    invoke = next(item for item in captured if item.get("op") == "invoke")
    assert invoke["tools"] == catalog
    assert invoke["messages"] == history


def test_session_open_forwards_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, object]] = []

    async def _fake_call(payload: dict[str, object]) -> dict[str, object]:
        captured.append(payload)
        if payload.get("op") == "open":
            return {"ok": True, "session_id": "sess_env"}
        return {"ok": True, "text": "ok", "tool_calls": []}

    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    monkeypatch.setattr("ageval_sdk.agent._parent_call", _fake_call)
    session = AgentSession(
        attempt_id="attempt_x",
        profile_id="judge",
        max_turns=1,
        environment="verification",
    )
    asyncio.run(session.invoke("score this"))
    opened = next(item for item in captured if item.get("op") == "open")
    assert opened["environment"] == "verification"


def test_record_observation_forwards_to_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    async def _fake_call(payload: dict[str, object]) -> dict[str, object]:
        captured.append(payload)
        if payload.get("op") == "open":
            return {"ok": True, "session_id": "sess_test"}
        if payload.get("op") == "record_observation":
            return {"ok": True, "tool_call_id": payload.get("tool_call_id")}
        return {
            "ok": True,
            "text": "",
            "invocation_id": "inv_1",
            "tool_calls": [
                {"id": "call_1", "name": "lookup", "arguments": {"q": "a"}},
            ],
        }

    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    monkeypatch.setattr("ageval_sdk.agent._parent_call", _fake_call)
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)
    asyncio.run(session.invoke("hi"))
    observed = asyncio.run(
        session.record_observation(
            "call_1",
            content='{"ok": true}',
            raw_output={"ok": True},
            function_name="lookup",
        )
    )
    assert observed["ok"] is True
    rec = next(item for item in captured if item.get("op") == "record_observation")
    assert rec["session_id"] == "sess_test"
    assert rec["invocation_id"] == "inv_1"
    assert rec["tool_call_id"] == "call_1"
    assert rec["function_name"] == "lookup"
    assert rec["raw_output"] == {"ok": True}


def test_unbound_session_reports_failure_instead_of_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGEVAL_AGENT_SERVICE_SOCK", raising=False)
    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)

    answer = asyncio.run(session.invoke("one"))

    assert answer["ok"] is False
    assert answer["error"] == "agent_session_unbound"
    assert answer["text"] == ""
    assert answer["structured"] is None


def test_preempted_parent_response_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from ageval_sdk.errors import AttemptPreempted

    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)

    async def _call(payload: dict) -> dict:
        if payload.get("op") == "open":
            return {"ok": True, "session_id": "sess_test"}
        return {"ok": False, "error": "attempt_preempted", "preempted": True}

    monkeypatch.setattr("ageval_sdk.agent._parent_call", _call)
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)
    with pytest.raises(AttemptPreempted):
        asyncio.run(session.invoke("one"))


def test_offline_gate_refuses_before_the_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGEVAL_OFFLINE_AGENT", "1")
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=2)

    answer = asyncio.run(session.invoke("one"))

    assert (answer["ok"], answer["error"]) == (False, "offline_forced")


def test_local_turn_budget_stops_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGEVAL_AGENT_SERVICE_SOCK", raising=False)
    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    session = AgentSession(attempt_id="attempt_x", profile_id="p", max_turns=1)

    async def _run() -> None:
        await session.invoke("one")
        with pytest.raises(RuntimeError, match="max_turns"):
            await session.invoke("two")

    asyncio.run(_run())


def test_agent_facade_builds_session() -> None:
    session = Agent(attempt_id="attempt_abc").session("solver", max_turns=3)
    assert isinstance(session, AgentSession)
    assert session.profile_id == "solver"
    assert session.provider_session_handle is None


def test_sdk_mcp_client_schema_conversion_and_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ageval.runtime.rpc_transport import AgentServiceServer
    from ageval_sdk import (
        McpClient,
        format_anthropic_tool_result,
        format_openai_tool_message,
        mcp_tools_for_anthropic,
        mcp_tools_for_openai,
    )

    sample = [
        {
            "server": "retail",
            "name": "find_customer",
            "description": "Lookup customer",
            "inputSchema": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            },
        }
    ]
    assert mcp_tools_for_openai(sample) == [
        {
            "type": "function",
            "function": {
                "name": "find_customer",
                "description": "Lookup customer",
                "parameters": {
                    "type": "object",
                    "properties": {"email": {"type": "string"}},
                    "required": ["email"],
                },
            },
        }
    ]
    assert mcp_tools_for_anthropic(sample) == [
        {
            "name": "find_customer",
            "description": "Lookup customer",
            "input_schema": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            },
        }
    ]

    class _StubService:
        def open_session(self, **kw: object) -> dict[str, object]:
            del kw
            return {"ok": True, "session_id": "s1"}

        def invoke(self, **kw: object) -> dict[str, object]:
            del kw
            return {"ok": True}

        def cancel_request(self, **kw: object) -> dict[str, object]:
            del kw
            return {"ok": True}

        def close_session(self, **kw: object) -> dict[str, object]:
            del kw
            return {"ok": True}

        def record_observation(self, **kw: object) -> dict[str, object]:
            del kw
            return {"ok": True}

        def mcp_list_tools(self, *, server: str | None = None) -> dict[str, object]:
            del server
            return {"ok": True, "tools": sample}

        def mcp_call_tool(
            self,
            *,
            server: str,
            name: str,
            arguments: object = None,
            session_id: str | None = None,
            tool_call_id: str | None = None,
            invocation_id: str | None = None,
        ) -> dict[str, object]:
            del session_id, tool_call_id, invocation_id
            return {
                "ok": True,
                "is_error": False,
                "server": server,
                "tool_name": name,
                "content": f"found:{arguments}",
                "structured_content": {"ok": True},
                "raw_output": {"content": [{"type": "text", "text": f"found:{arguments}"}]},
            }

        def seal_run(self) -> None:
            return None

        def open_session_ids(self) -> list[str]:
            return []

    import shutil
    import tempfile

    sock_dir = Path(tempfile.mkdtemp(prefix="ageval-mcp-"))
    sock = sock_dir / "a.sock"
    srv = AgentServiceServer(_StubService(), sock)  # type: ignore[arg-type]
    srv.start()
    monkeypatch.setenv("AGEVAL_AGENT_SERVICE_SOCK", str(sock))
    try:

        async def _drive() -> None:
            client = McpClient()
            tools = await client.openai_tools()
            assert tools[0]["function"]["name"] == "find_customer"  # type: ignore[index]
            res = await client.call_tool(
                "find_customer",
                {"email": "alex@example.com"},
                tool_call_id="call_9",
            )
            assert res.server == "retail"
            assert res.is_error is False
            assert format_openai_tool_message(res) == {
                "role": "tool",
                "tool_call_id": "call_9",
                "content": "found:{'email': 'alex@example.com'}",
            }
            assert format_anthropic_tool_result(res) == {
                "type": "tool_result",
                "tool_use_id": "call_9",
                "content": "found:{'email': 'alex@example.com'}",
            }

        asyncio.run(_drive())
    finally:
        srv.stop()
        shutil.rmtree(sock_dir, ignore_errors=True)
