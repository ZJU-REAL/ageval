"""Unix domain socket JSON-RPC transport, framing, and routing for ParentAgentService.

Worker/SDK processes talk length-prefixed JSON over a Unix domain socket.
Framing, request dispatch, and socket lifecycle live here so they can be
tested independently of session/quota/executor orchestration.
"""

from __future__ import annotations

import contextlib
import json
import socket
import struct
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, TypedDict

MAX_FRAME_BYTES = 4_000_000

type RpcPayload = dict[str, object]


class ToolCallPayload(TypedDict):
    """Serialized tool call returned to the task worker."""

    id: str
    name: str
    arguments: dict[str, object]


def invoke_refusal(error: str) -> RpcPayload:
    """Standard pre-effect refusal payload for ``invoke``."""
    return {
        "ok": False,
        "error": error,
        "text": "",
        "structured": None,
        "provider_session_handle": None,
        "tool_calls": [],
    }


def preempt_refusal() -> RpcPayload:
    """The next turn must not start. The completed turn is already in the log."""
    body = invoke_refusal("attempt_preempted")
    body["preempted"] = True
    return body


class AgentServiceRpcHandler(Protocol):
    """Target interface invoked by ``dispatch_rpc`` and ``AgentServiceServer``."""

    def open_session(
        self,
        *,
        profile_id: str,
        actor_id: str | None = None,
        environment: str | None = None,
    ) -> RpcPayload: ...

    def invoke(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any = None,
        messages: Any = None,
        request_id: str | None = None,
        turn_index: int | None = None,
    ) -> RpcPayload: ...

    def cancel_request(self, *, session_id: str, request_id: str) -> RpcPayload: ...

    def close_session(self, *, session_id: str) -> RpcPayload: ...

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
    ) -> RpcPayload: ...

    def mcp_list_tools(self, *, server: str | None = None) -> RpcPayload: ...

    def mcp_call_tool(
        self,
        *,
        server: str,
        name: str,
        arguments: Mapping[str, object] | None = None,
        session_id: str | None = None,
        tool_call_id: str | None = None,
        invocation_id: str | None = None,
    ) -> RpcPayload: ...

    def seal_run(self) -> None: ...

    def open_session_ids(self) -> list[str]: ...


class FrameTooLargeError(ValueError):
    """Incoming length-prefixed frame exceeded ``MAX_FRAME_BYTES``."""

    def __init__(self, size: int) -> None:
        super().__init__(f"frame too large ({size} > {MAX_FRAME_BYTES})")


class SocketClosedError(EOFError):
    """Peer closed the Unix socket before sending a complete frame."""

    def __init__(self) -> None:
        super().__init__("socket closed")


def read_exact(conn: socket.socket, n: int) -> bytes:
    """Read exactly ``n`` bytes from ``conn`` or raise ``SocketClosedError``."""
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise SocketClosedError()
        buf += chunk
    return buf


def recv_frame(conn: socket.socket) -> dict[str, object]:
    """Decode one length-prefixed UTF-8 JSON object from ``conn``."""
    hdr = read_exact(conn, 4)
    (size,) = struct.unpack("!I", hdr)
    if size > MAX_FRAME_BYTES:
        raise FrameTooLargeError(size)
    body = read_exact(conn, size)
    decoded = json.loads(body.decode("utf-8"))
    if not isinstance(decoded, dict):
        return {}
    return decoded


def send_frame(conn: socket.socket, obj: Mapping[str, object]) -> None:
    """Encode ``obj`` as a length-prefixed UTF-8 JSON frame on ``conn``."""
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    conn.sendall(struct.pack("!I", len(raw)) + raw)


def _non_empty_str(raw: object) -> str | None:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _exact_non_empty_str(raw: object) -> str | None:
    if isinstance(raw, str) and raw:
        return raw
    return None


def _optional_int(raw: object) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def dispatch_rpc(service: AgentServiceRpcHandler, req: Mapping[str, object]) -> RpcPayload:
    """Route a single decoded JSON-RPC request frame to ``service``."""
    op = req.get("op")
    if op == "open":
        # Client-supplied attempt_id is ignored; parent binding is authoritative.
        return service.open_session(
            profile_id=str(req.get("profile_id") or ""),
            actor_id=_non_empty_str(req.get("actor_id")),
            environment=_non_empty_str(req.get("environment")),
        )
    if op == "invoke":
        tools = req.get("tools")
        messages = req.get("messages")
        request_id = req.get("request_id")
        return service.invoke(
            session_id=str(req.get("session_id") or ""),
            prompt=str(req.get("prompt") or ""),
            tools=tools if isinstance(tools, list) else None,
            messages=messages if isinstance(messages, list) else None,
            request_id=request_id if isinstance(request_id, str) else None,
            turn_index=_optional_int(req.get("turn_index")),
        )
    if op == "cancel":
        return service.cancel_request(
            session_id=str(req.get("session_id") or ""),
            request_id=str(req.get("request_id") or ""),
        )
    if op == "close":
        return service.close_session(session_id=str(req.get("session_id") or ""))
    if op == "record_observation":
        return service.record_observation(
            session_id=str(req.get("session_id") or ""),
            tool_call_id=str(req.get("tool_call_id") or ""),
            content=str(req.get("content") or ""),
            invocation_id=_exact_non_empty_str(req.get("invocation_id")),
            function_name=_exact_non_empty_str(req.get("function_name")),
            raw_output=req.get("raw_output"),
            error=bool(req.get("error")),
        )
    if op == "mcp_list_tools":
        return service.mcp_list_tools(server=_non_empty_str(req.get("server")))
    if op == "mcp_call_tool":
        raw_args = req.get("arguments")
        args_map = raw_args if isinstance(raw_args, Mapping) else {}
        return service.mcp_call_tool(
            server=str(req.get("server") or ""),
            name=str(req.get("name") or ""),
            arguments=args_map,
            session_id=_non_empty_str(req.get("session_id")),
            tool_call_id=_exact_non_empty_str(req.get("tool_call_id")),
            invocation_id=_exact_non_empty_str(req.get("invocation_id")),
        )
    return {"ok": False, "error": "unknown_op"}


class AgentServiceServer[TService: AgentServiceRpcHandler]:
    """Unix-socket server exposing an ``AgentServiceRpcHandler`` to the task worker."""

    def __init__(self, service: TService, socket_path: Path) -> None:
        self.service: TService = service
        self.socket_path = socket_path
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._server: socket.socket | None = None
        self._handlers: set[threading.Thread] = set()
        self._handler_lock = threading.Lock()

    def start(self) -> None:
        if self.socket_path.exists():
            self.socket_path.unlink()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        # A box may run as its own uid; the socket sits in a private directory,
        # so the reachable surface is still only this Attempt.
        self.socket_path.chmod(0o666)
        srv.listen(128)
        srv.settimeout(0.5)
        self._server = srv
        self._thread = threading.Thread(target=self._loop, name="ageval-agent-service", daemon=True)
        self._thread.start()

    def seal_run(self) -> None:
        """Close run-phase sessions; leave the socket up for evaluate."""
        self.service.seal_run()

    def stop(self) -> None:
        """Close every session, then the socket. No Agent can write after this."""
        for session_id in self.service.open_session_ids():
            self.service.close_session(session_id=session_id)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for handler in list(self._handlers):
            handler.join(timeout=2.0)
        if self._server is not None:
            with contextlib.suppress(OSError):
                self._server.close()
        if self.socket_path.exists():
            with contextlib.suppress(OSError):
                self.socket_path.unlink()

    def _loop(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            handler = threading.Thread(
                target=self._serve_one,
                args=(conn,),
                name="ageval-agent-request",
                daemon=True,
            )
            with self._handler_lock:
                self._handlers.add(handler)
            handler.start()

    def _serve_one(self, conn: socket.socket) -> None:
        try:
            with conn:
                try:
                    req = recv_frame(conn)
                    resp = dispatch_rpc(self.service, req)
                    send_frame(conn, resp)
                except Exception as exc:  # noqa: BLE001 — wire boundary returns structured error
                    with contextlib.suppress(OSError):
                        send_frame(
                            conn,
                            {
                                "ok": False,
                                "error": type(exc).__name__,
                                "message": str(exc),
                            },
                        )
        finally:
            with self._handler_lock:
                self._handlers.discard(threading.current_thread())


def agent_service_client_call(sock_path: str, payload: Mapping[str, object]) -> dict[str, object]:
    """Send one length-prefixed JSON-RPC request over a Unix socket."""
    from ageval.runtime.offline import is_offline_agent

    if is_offline_agent() and payload.get("op") == "invoke":
        return {"ok": False, "error": "offline_forced", "structured": None}
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.connect(sock_path)
        send_frame(conn, payload)
        return recv_frame(conn)
    finally:
        conn.close()
