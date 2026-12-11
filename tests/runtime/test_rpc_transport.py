"""Unit tests for Unix socket JSON-RPC framing, routing, and server lifecycle."""

from __future__ import annotations

import socket
import struct
import tempfile
from pathlib import Path
from typing import Any

import pytest

from ageval.runtime.agent_service_protocol import AgentServiceServer as CompatServer
from ageval.runtime.rpc_transport import (
    MAX_FRAME_BYTES,
    AgentServiceServer,
    FrameTooLargeError,
    RpcPayload,
    SocketClosedError,
    agent_service_client_call,
    dispatch_rpc,
    recv_frame,
    send_frame,
)


class _StubHandler:
    def __init__(self, *, fail_op: str | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.open_ids: list[str] = ["sess_1"]
        self.sealed = False
        self.fail_op = fail_op

    def open_session(
        self,
        *,
        profile_id: str,
        actor_id: str | None = None,
        environment: str | None = None,
    ) -> RpcPayload:
        self.calls.append(
            ("open", {"profile_id": profile_id, "actor_id": actor_id, "environment": environment})
        )
        return {"ok": True, "session_id": "sess_1"}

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
        if self.fail_op == "invoke":
            raise RuntimeError("boom")
        self.calls.append(
            (
                "invoke",
                {
                    "session_id": session_id,
                    "prompt": prompt,
                    "tools": tools,
                    "messages": messages,
                    "request_id": request_id,
                    "turn_index": turn_index,
                },
            )
        )
        return {"ok": True, "text": prompt}

    def cancel_request(self, *, session_id: str, request_id: str) -> RpcPayload:
        self.calls.append(("cancel", {"session_id": session_id, "request_id": request_id}))
        return {"ok": True, "drained": True}

    def close_session(self, *, session_id: str) -> RpcPayload:
        self.calls.append(("close", {"session_id": session_id}))
        if session_id in self.open_ids:
            self.open_ids.remove(session_id)
        return {"ok": True}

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
        self.calls.append(
            (
                "record_observation",
                {
                    "session_id": session_id,
                    "tool_call_id": tool_call_id,
                    "content": content,
                    "invocation_id": invocation_id,
                    "function_name": function_name,
                    "raw_output": raw_output,
                    "error": error,
                },
            )
        )
        return {"ok": True, "tool_call_id": tool_call_id}

    def seal_run(self) -> None:
        self.sealed = True

    def open_session_ids(self) -> list[str]:
        return list(self.open_ids)


def test_frame_round_trip_and_limits() -> None:
    left, right = socket.socketpair()
    try:
        send_frame(left, {"op": "open", "profile_id": "solver"})
        assert recv_frame(right) == {"op": "open", "profile_id": "solver"}

        left.sendall(struct.pack("!I", MAX_FRAME_BYTES + 1))
        with pytest.raises(FrameTooLargeError):
            recv_frame(right)
    finally:
        left.close()
        right.close()


def test_recv_frame_raises_on_premature_eof() -> None:
    left, right = socket.socketpair()
    try:
        left.sendall(struct.pack("!I", 10) + b"abc")
        left.close()
        with pytest.raises(SocketClosedError):
            recv_frame(right)
    finally:
        right.close()


def test_dispatch_rpc_normalizes_all_operations() -> None:
    handler = _StubHandler()

    assert dispatch_rpc(
        handler,
        {
            "op": "open",
            "profile_id": "solver",
            "actor_id": " a1 ",
            "environment": "  ",
            "attempt_id": "x",
        },
    ) == {"ok": True, "session_id": "sess_1"}
    assert handler.calls[-1] == (
        "open",
        {"profile_id": "solver", "actor_id": "a1", "environment": None},
    )

    assert dispatch_rpc(
        handler,
        {
            "op": "invoke",
            "session_id": "sess_1",
            "prompt": "hi",
            "tools": "not-a-list",
            "messages": [{"role": "user", "content": "hi"}],
            "request_id": "req_1",
            "turn_index": True,
        },
    ) == {"ok": True, "text": "hi"}
    assert handler.calls[-1] == (
        "invoke",
        {
            "session_id": "sess_1",
            "prompt": "hi",
            "tools": None,
            "messages": [{"role": "user", "content": "hi"}],
            "request_id": "req_1",
            "turn_index": None,
        },
    )

    assert dispatch_rpc(
        handler, {"op": "cancel", "session_id": "sess_1", "request_id": "req_1"}
    ) == {
        "ok": True,
        "drained": True,
    }
    assert dispatch_rpc(handler, {"op": "close", "session_id": "sess_1"}) == {"ok": True}
    assert dispatch_rpc(
        handler,
        {
            "op": "record_observation",
            "session_id": "sess_1",
            "tool_call_id": "tc_1",
            "content": "out",
            "invocation_id": "",
            "function_name": "lookup",
            "raw_output": {"v": 1},
            "error": 1,
        },
    ) == {"ok": True, "tool_call_id": "tc_1"}
    assert handler.calls[-1] == (
        "record_observation",
        {
            "session_id": "sess_1",
            "tool_call_id": "tc_1",
            "content": "out",
            "invocation_id": None,
            "function_name": "lookup",
            "raw_output": {"v": 1},
            "error": True,
        },
    )
    assert dispatch_rpc(handler, {"op": "bogus"}) == {"ok": False, "error": "unknown_op"}


def test_server_round_trip_crash_envelope_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGEVAL_OFFLINE_AGENT", raising=False)
    assert CompatServer is AgentServiceServer
    handler = _StubHandler(fail_op="invoke")
    sock_path = Path(tempfile.mkdtemp(prefix="ageval-rpc-")) / "agent.sock"
    server = AgentServiceServer(handler, sock_path)
    server.start()
    try:
        opened = agent_service_client_call(str(sock_path), {"op": "open", "profile_id": "solver"})
        assert opened == {"ok": True, "session_id": "sess_1"}
        crashed = agent_service_client_call(
            str(sock_path), {"op": "invoke", "session_id": "sess_1", "prompt": "hi"}
        )
        assert crashed == {"ok": False, "error": "RuntimeError", "message": "boom"}
        server.seal_run()
        assert handler.sealed is True
    finally:
        server.stop()
    assert not sock_path.exists()
    assert handler.open_ids == []


def test_client_call_short_circuits_offline_invoke(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGEVAL_OFFLINE_AGENT", "1")
    resp = agent_service_client_call("/nonexistent/socket.sock", {"op": "invoke", "prompt": "x"})
    assert resp == {"ok": False, "error": "offline_forced", "structured": None}
