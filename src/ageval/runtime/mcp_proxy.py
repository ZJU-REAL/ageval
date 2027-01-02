"""Thin MCP recording proxy at the protocol boundary.

Forwards standard MCP JSON-RPC (``tools/list``, ``tools/call``, etc.) verbatim
to upstream ``stdio``, ``http`` (Streamable HTTP), or ``sse`` MCP servers while
emitting redacted pre-effect (``in_flight``) and post-effect (``completed``)
``tool_call`` records (``tool_kind: "mcp"``) into ``activity.jsonl``.

Exposes a ``stdio`` front-end (``mcp_stdio_shim.py``) to ACP agents by default,
and validates ``agentCapabilities.mcpCapabilities`` when direct HTTP/SSE is
explicitly requested (failing with ``mcp_transport_unsupported``).
"""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import urljoin

from ageval.environments.box_state import ENV_STATE_DIR
from ageval.environments.protocol import WORKSPACE_PATH
from ageval.evidence.activity_log import ActivityLog
from ageval.runtime.activity_bridge import InvokeActivityBridge
from ageval.runtime.mcp_runtime import (
    MCP_PROTOCOL_VERSION,
    McpRpcError,
    McpRuntimeManager,
    McpServerHandle,
    McpTransportError,
    unwrap_jsonrpc_result,
)

MCP_TRANSPORT_UNSUPPORTED = "mcp_transport_unsupported"
_MAX_FRAME_BYTES = 16_000_000
_SHIM_SOURCE = Path(__file__).with_name("mcp_stdio_shim.py")


class McpHttpClient:
    """Stdlib MCP Streamable HTTP client (JSON or SSE response body)."""

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        name: str = "",
    ) -> None:
        self._url = url
        self._headers = dict(headers or {})
        self._name = name
        self._lock = threading.Lock()
        self._next_id = 0
        self._session_id: str | None = None
        self._initialized = False

    def ensure_initialized(self, *, timeout: float = 30.0) -> dict[str, object]:
        with self._lock:
            if self._initialized:
                return {}
        result = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ageval-mcp-proxy", "version": "1"},
            },
            timeout=timeout,
        )
        with contextlib.suppress(McpTransportError, McpRpcError, OSError):
            self.notify("notifications/initialized", {}, timeout=min(timeout, 10.0))
        with self._lock:
            self._initialized = True
        return result

    def request(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, object]:
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            session_id = self._session_id
        frame: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = dict(params)
        body = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(self._url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    with self._lock:
                        self._session_id = sid.strip()
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            err_msg = f"mcp http {self._name!r} status {exc.code}: {detail}"
            raise McpTransportError(err_msg) from exc
        except (urllib.error.URLError, OSError) as exc:
            err_msg = f"mcp http {self._name!r} failed: {exc}"
            raise McpTransportError(err_msg) from exc

        msg = _decode_http_or_sse_jsonrpc(raw, content_type=ctype, req_id=req_id)
        return unwrap_jsonrpc_result(msg)

    def notify(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 10.0,
    ) -> None:
        frame: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            frame["params"] = dict(params)
        body = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        with self._lock:
            if self._session_id:
                headers["Mcp-Session-Id"] = self._session_id
        req = urllib.request.Request(self._url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))):
            return

    def close(self) -> None:
        return None


class McpSseClient:
    """Stdlib legacy MCP HTTP+SSE client (GET event stream + POST message endpoint)."""

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        name: str = "",
    ) -> None:
        self._url = url
        self._headers = dict(headers or {})
        self._name = name
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, Queue[dict[str, object]]] = {}
        self._endpoint: str | None = None
        self._endpoint_ready = threading.Event()
        self._closed = threading.Event()
        self._initialized = False
        self._resp: object = None
        self._reader: threading.Thread | None = None

    def ensure_initialized(self, *, timeout: float = 30.0) -> dict[str, object]:
        with self._lock:
            if self._initialized:
                return {}
        self._connect(timeout=timeout)
        result = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ageval-mcp-proxy", "version": "1"},
            },
            timeout=timeout,
        )
        with contextlib.suppress(McpTransportError, McpRpcError, OSError):
            self.notify("notifications/initialized", {}, timeout=min(timeout, 10.0))
        with self._lock:
            self._initialized = True
        return result

    def _connect(self, *, timeout: float) -> None:
        if self._reader is not None:
            return
        headers = {"Accept": "text/event-stream", **self._headers}
        req = urllib.request.Request(self._url, headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=max(1.0, float(timeout)))
        except (urllib.error.URLError, OSError) as exc:
            err_msg = f"mcp sse {self._name!r} connect failed: {exc}"
            raise McpTransportError(err_msg) from exc
        self._resp = resp
        self._reader = threading.Thread(
            target=self._read_sse,
            args=(resp,),
            name=f"ageval-mcp-sse-{self._name}",
            daemon=True,
        )
        self._reader.start()
        if not self._endpoint_ready.wait(timeout=max(1.0, float(timeout))):
            self.close()
            err_msg = f"mcp sse {self._name!r} did not send endpoint event"
            raise McpTransportError(err_msg)

    def _read_sse(self, resp: object) -> None:
        event_name = "message"
        data_lines: list[str] = []
        try:
            while not self._closed.is_set():
                readline = getattr(resp, "readline", None)
                if not callable(readline):
                    break
                raw_line = readline()
                if not raw_line:
                    break
                line = (
                    raw_line.decode("utf-8", errors="replace")
                    if isinstance(raw_line, bytes)
                    else str(raw_line)
                ).rstrip("\r\n")
                if not line:
                    if data_lines:
                        self._on_sse_event(event_name, "\n".join(data_lines))
                    event_name = "message"
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
        except (OSError, ValueError, AttributeError):
            pass
        finally:
            self._wake_pending()

    def _on_sse_event(self, event_name: str, data: str) -> None:
        if event_name == "endpoint":
            self._endpoint = urljoin(self._url, data.strip())
            self._endpoint_ready.set()
            return
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        msg_id = msg.get("id")
        if isinstance(msg_id, int) and not isinstance(msg_id, bool):
            with self._lock:
                inbox = self._pending.get(msg_id)
            if inbox is not None:
                inbox.put(msg)

    def request(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, object]:
        self._connect(timeout=timeout)
        assert self._endpoint is not None
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            inbox: Queue[dict[str, object]] = Queue()
            self._pending[req_id] = inbox
        frame: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = dict(params)
        body = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        req = urllib.request.Request(self._endpoint, data=body, headers=headers, method="POST")
        try:
            try:
                with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))) as resp:
                    raw = resp.read()
                    if raw.strip():
                        with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
                            direct = json.loads(raw.decode("utf-8"))
                            if isinstance(direct, dict) and direct.get("id") == req_id:
                                inbox.put(direct)
            except (urllib.error.URLError, OSError) as exc:
                err_msg = f"mcp sse {self._name!r} post failed: {exc}"
                raise McpTransportError(err_msg) from exc
            try:
                msg = inbox.get(timeout=max(0.5, float(timeout)))
            except Empty as exc:
                err_msg = f"mcp sse {self._name!r} timed out on {method}"
                raise TimeoutError(err_msg) from exc
        finally:
            with self._lock:
                self._pending.pop(req_id, None)
        if msg.get("__eof__") is True:
            err_msg = f"mcp sse {self._name!r} stream closed before responding to {method}"
            raise McpTransportError(err_msg)
        return unwrap_jsonrpc_result(msg)

    def notify(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 10.0,
    ) -> None:
        if not self._endpoint:
            return
        frame: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            frame["params"] = dict(params)
        body = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        req = urllib.request.Request(self._endpoint, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))):
            return

    def close(self) -> None:
        self._closed.set()
        resp = self._resp
        self._resp = None
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            with contextlib.suppress(OSError, ValueError):
                close_fn()
        self._wake_pending()

    def _wake_pending(self) -> None:
        with self._lock:
            waiters = list(self._pending.values())
        for inbox in waiters:
            inbox.put({"__eof__": True})


def _decode_http_or_sse_jsonrpc(
    raw: bytes,
    *,
    content_type: str,
    req_id: int,
) -> dict[str, object]:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    if "text/event-stream" in content_type or text.startswith("event:") or text.startswith("data:"):
        last_obj: dict[str, object] = {}
        data_buf: list[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_buf.append(line[5:].lstrip())
            elif not line.strip() and data_buf:
                candidate = "\n".join(data_buf)
                data_buf = []
                with contextlib.suppress(json.JSONDecodeError):
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        last_obj = parsed
                        if parsed.get("id") == req_id:
                            return parsed
        if data_buf:
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads("\n".join(data_buf))
                if isinstance(parsed, dict):
                    return parsed
        return last_obj
    parsed = json.loads(text)
    return parsed if isinstance(parsed, dict) else {}


def extract_mcp_text_content(result: Mapping[str, object]) -> str:
    """Flatten MCP ``tools/call`` ``content`` blocks into readable text."""
    blocks = result.get("content")
    if isinstance(blocks, list):
        parts: list[str] = []
        for item in blocks:
            if isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                else:
                    parts.append(json.dumps(dict(item), ensure_ascii=False, default=str))
            elif isinstance(item, str):
                parts.append(item)
        if parts:
            return "\n".join(parts)
    if "structuredContent" in result and result["structuredContent"] is not None:
        return json.dumps(result["structuredContent"], ensure_ascii=False, default=str)
    return json.dumps(dict(result), ensure_ascii=False, default=str)


def validate_acp_mcp_capabilities(
    descriptors: Sequence[Mapping[str, object]],
    mcp_capabilities: object,
) -> None:
    """Enforce ACP ``agentCapabilities.mcpCapabilities`` for explicit direct HTTP/SSE.

    Default proxy-wrapped servers use ``stdio`` (universal across ACP entries).
    When ``direct: True`` requests HTTP or SSE directly on the ACP agent, fail
    explicitly with ``mcp_transport_unsupported`` if the agent does not
    advertise support for that transport.
    """
    supports_http = False
    supports_sse = False
    if isinstance(mcp_capabilities, Mapping):
        supports_http = bool(mcp_capabilities.get("http"))
        supports_sse = bool(mcp_capabilities.get("sse"))
    elif mcp_capabilities is not None:
        supports_http = bool(getattr(mcp_capabilities, "http", False))
        supports_sse = bool(getattr(mcp_capabilities, "sse", False))

    for desc in descriptors:
        if desc.get("direct") is not True:
            continue
        transport = str(desc.get("transport") or "").strip().lower()
        if transport == "http" and not supports_http:
            raise RuntimeError(MCP_TRANSPORT_UNSUPPORTED)
        if transport == "sse" and not supports_sse:
            raise RuntimeError(MCP_TRANSPORT_UNSUPPORTED)


class McpRecordingProxy:
    """Unified recording proxy routing both HTTP and ACP MCP calls through ``activity.jsonl``."""

    def __init__(
        self,
        runtime: McpRuntimeManager,
        *,
        activity: ActivityLog | None = None,
        elapsed_ms_provider: Callable[[], float | int | None] | None = None,
    ) -> None:
        self._runtime = runtime
        self._activity = activity
        self._elapsed_ms_provider = elapsed_ms_provider
        self._lock = threading.Lock()
        self._call_counter = 0
        self._http_clients: dict[str, McpHttpClient | McpSseClient] = {}
        self._active_context: tuple[str, str] = ("", "")
        # Front-end listener state (Unix socket for shared-host boxes; dir RPC for isolated boxes).
        self._sock_dir: Path | None = None
        self._sock_path: Path | None = None
        self._server_sock: socket.socket | None = None
        self._rpc_dir: Path | None = None
        self._shim_path: Path | None = None
        self._shim_box_path: str | None = None
        self._rpc_box_path: str | None = None
        self._box_python: str = sys.executable
        self._stop = threading.Event()
        self._frontend_thread: threading.Thread | None = None
        self._handlers: set[threading.Thread] = set()
        self._handler_lock = threading.Lock()

    def set_active_invoke(self, session_id: str, invoke_request_id: str) -> None:
        """Bind current session/invoke linkage for incoming ACP stdio-shim calls."""
        with self._lock:
            self._active_context = (session_id, invoke_request_id)

    def clear_active_invoke(self) -> None:
        with self._lock:
            self._active_context = ("", "")

    def _bridge(self) -> InvokeActivityBridge:
        return InvokeActivityBridge(
            activity=self._activity,
            elapsed_ms_provider=self._elapsed_ms_provider,
        )

    def _handle(self, server: str) -> McpServerHandle:
        found = self._runtime.servers.get(server)
        if found is None:
            err_msg = f"unknown mcp server: {server!r}"
            raise McpTransportError(err_msg)
        return found

    def _upstream_request(
        self,
        handle: McpServerHandle,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, object]:
        if handle.transport == "stdio":
            if handle.client is None:
                err_msg = f"mcp stdio server {handle.name!r} is not running"
                raise McpTransportError(err_msg)
            return handle.client.request(method, params, timeout=timeout)
        client = self._get_remote_client(handle)
        init_res = client.ensure_initialized(timeout=min(timeout, 30.0))
        server_info = init_res.get("serverInfo")
        if isinstance(server_info, dict):
            ver = server_info.get("version")
            if isinstance(ver, str) and ver.strip():
                handle.server_version = ver.strip()
        return client.request(method, params, timeout=timeout)

    def _get_remote_client(self, handle: McpServerHandle) -> McpHttpClient | McpSseClient:
        with self._lock:
            existing = self._http_clients.get(handle.name)
            if existing is not None:
                return existing
            assert handle.url is not None
            client: McpHttpClient | McpSseClient
            if handle.transport == "sse":
                client = McpSseClient(
                    handle.url,
                    headers=handle.resolved_headers,
                    name=handle.name,
                )
            else:
                client = McpHttpClient(
                    handle.url,
                    headers=handle.resolved_headers,
                    name=handle.name,
                )
            self._http_clients[handle.name] = client
            return client

    def list_tools(
        self,
        *,
        server: str | None = None,
        timeout: float = 30.0,
    ) -> list[dict[str, object]]:
        """Forward ``tools/list`` verbatim and return tool descriptors tagged with server."""
        targets = [self._handle(server)] if server else list(self._runtime.servers.values())
        tools: list[dict[str, object]] = []
        for handle in targets:
            resp = self._upstream_request(handle, "tools/list", {}, timeout=timeout)
            raw_tools = resp.get("tools")
            if not isinstance(raw_tools, list):
                continue
            for item in raw_tools:
                if not isinstance(item, Mapping):
                    continue
                row = dict(item)
                row["server"] = handle.name
                tools.append(row)
        return tools

    def call_tool(
        self,
        server: str,
        tool_name: str,
        arguments: Mapping[str, object] | None = None,
        *,
        session_id: str = "",
        invoke_request_id: str = "",
        tool_call_id: str | None = None,
        timeout: float = 60.0,
    ) -> dict[str, object]:
        """Record pre-effect ``in_flight``, forward ``tools/call``, record ``completed``."""
        handle = self._handle(server)
        args_dict = dict(arguments or {})
        with self._lock:
            self._call_counter += 1
            call_index = self._call_counter
            active_session, active_invoke = self._active_context
        eff_session = session_id or active_session or "mcp"
        eff_invoke = invoke_request_id or active_invoke
        eff_call_id = (tool_call_id or "").strip() or f"mcp_{handle.name}_{call_index}"
        request_id = f"mcp_{eff_session}_{eff_call_id}_{call_index}"

        bridge = self._bridge()
        # 1. Pre-effect: persist redacted in_flight record BEFORE calling upstream.
        bridge.log_mcp_tool_inflight(
            request_id=request_id,
            session_id=eff_session,
            invoke_request_id=eff_invoke,
            tool_call_id=eff_call_id,
            server=handle.name,
            server_version=handle.server_version,
            tool_name=tool_name,
            arguments=args_dict,
            call_index=call_index,
            timeout_sec=timeout,
        )

        started = time.monotonic()
        is_error = False
        raw_result: dict[str, object]
        try:
            raw_result = self._upstream_request(
                handle,
                "tools/call",
                {"name": tool_name, "arguments": args_dict},
                timeout=timeout,
            )
            is_error = bool(raw_result.get("isError"))
        except (McpRpcError, McpTransportError, TimeoutError, OSError) as exc:
            is_error = True
            raw_result = {
                "isError": True,
                "content": [{"type": "text", "text": str(exc)}],
            }
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 3)
        text_content = extract_mcp_text_content(raw_result)
        structured = raw_result.get("structuredContent")

        # 2. Post-effect: persist redacted completed record AFTER upstream returns.
        bridge.log_mcp_tool_completed(
            request_id=request_id,
            session_id=eff_session,
            invoke_request_id=eff_invoke,
            tool_call_id=eff_call_id,
            server=handle.name,
            server_version=handle.server_version,
            tool_name=tool_name,
            is_error=is_error,
            content=text_content,
            raw_output=raw_result,
            structured_content=structured,
            call_index=call_index,
            elapsed_ms=elapsed_ms,
        )
        return raw_result

    def handle_jsonrpc(
        self,
        server: str,
        frame: Mapping[str, object],
    ) -> dict[str, object] | None:
        """Handle one MCP JSON-RPC frame for *server* from the stdio front-end."""
        method = str(frame.get("method") or "")
        msg_id = frame.get("id")
        if msg_id is None:
            # Notifications require no reply.
            return None
        params_raw = frame.get("params")
        params = dict(params_raw) if isinstance(params_raw, Mapping) else {}
        try:
            handle = self._handle(server)
            if method == "initialize":
                result: dict[str, object] = {
                    "protocolVersion": str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION),
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": handle.name,
                        "version": handle.server_version or "1.0.0",
                    },
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = self._upstream_request(handle, "tools/list", params)
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                raw_args = params.get("arguments")
                tool_args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
                result = self.call_tool(handle.name, tool_name, tool_args)
            else:
                result = self._upstream_request(handle, method, params)
        except McpRpcError as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {
                    "code": exc.code if exc.code is not None else -32000,
                    "message": exc.message,
                },
            }
        except Exception as exc:  # noqa: BLE001 — wire boundary
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(exc)},
            }
        else:
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    # --- ACP stdio front-end lifecycle --------------------------------------

    def start_frontend(self, host: object) -> None:
        """Start parent listener and stage stdlib shim for ACP ``McpServerStdio``."""
        if not self._runtime.servers:
            return
        py_cmd = getattr(host, "python_command", ("python3",))
        if isinstance(py_cmd, tuple | list) and py_cmd:
            self._box_python = str(py_cmd[0])
        visible_fn = getattr(host, "visible_path", None)
        shares_host_fs = callable(visible_fn) and str(visible_fn(WORKSPACE_PATH)) != WORKSPACE_PATH
        state_root = getattr(host, "state_root", None)
        if shares_host_fs:
            self._start_unix_socket()
            self._shim_box_path = str(_SHIM_SOURCE)
            return
        if isinstance(state_root, Path):
            state_root.mkdir(parents=True, exist_ok=True)
            shim_dest = state_root / "ageval_mcp_stdio_shim.py"
            shutil.copy2(_SHIM_SOURCE, shim_dest)
            with contextlib.suppress(OSError):
                shim_dest.chmod(0o755)
            rpc_dir = state_root / "mcp-rpc"
            rpc_dir.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                rpc_dir.chmod(0o777)
            self._shim_path = shim_dest
            self._rpc_dir = rpc_dir
            self._shim_box_path = f"{ENV_STATE_DIR}/ageval_mcp_stdio_shim.py"
            self._rpc_box_path = f"{ENV_STATE_DIR}/mcp-rpc"
            self._start_rpc_dir_watcher()
            return
        self._start_unix_socket()
        self._shim_box_path = str(_SHIM_SOURCE)

    def stop_frontend(self) -> None:
        """Stop front-end listener and close any upstream HTTP/SSE clients."""
        self._stop.set()
        if self._server_sock is not None:
            with contextlib.suppress(OSError):
                self._server_sock.close()
            self._server_sock = None
        if self._frontend_thread is not None:
            self._frontend_thread.join(timeout=2.0)
            self._frontend_thread = None
        for handler in list(self._handlers):
            handler.join(timeout=2.0)
        if self._sock_path is not None:
            with contextlib.suppress(OSError):
                self._sock_path.unlink(missing_ok=True)
            self._sock_path = None
        if self._sock_dir is not None:
            shutil.rmtree(self._sock_dir, ignore_errors=True)
            self._sock_dir = None
        if self._rpc_dir is not None:
            shutil.rmtree(self._rpc_dir, ignore_errors=True)
            self._rpc_dir = None
        if self._shim_path is not None:
            with contextlib.suppress(OSError):
                self._shim_path.unlink(missing_ok=True)
            self._shim_path = None
        self._rpc_box_path = None
        self._shim_box_path = None
        with self._lock:
            clients = list(self._http_clients.values())
            self._http_clients.clear()
        for client in clients:
            with contextlib.suppress(OSError, RuntimeError):
                client.close()

    def acp_server_descriptors(self) -> list[dict[str, object]]:
        """Build ACP ``mcpServers`` descriptors (default stdio proxy front-end)."""
        out: list[dict[str, object]] = []
        for handle in self._runtime.servers.values():
            if handle.direct:
                out.append(
                    {
                        "name": handle.name,
                        "transport": handle.transport,
                        "url": handle.url or "",
                        "headers": dict(handle.resolved_headers),
                        "direct": True,
                    }
                )
                continue
            args: list[str] = [self._shim_box_path or str(_SHIM_SOURCE), "--server", handle.name]
            if self._sock_path is not None:
                args.extend(["--socket", str(self._sock_path)])
            elif self._rpc_box_path is not None:
                args.extend(["--rpc-dir", self._rpc_box_path])
            out.append(
                {
                    "name": handle.name,
                    "transport": "stdio",
                    "command": self._box_python,
                    "args": args,
                    "env": {},
                    "direct": False,
                }
            )
        return out

    def _start_unix_socket(self) -> None:
        sock_dir = Path(tempfile.mkdtemp(prefix="ageval-mcp-"))
        sock_path = sock_dir / "proxy.sock"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        sock_path.chmod(0o600)
        srv.listen(64)
        srv.settimeout(0.25)
        self._sock_dir = sock_dir
        self._sock_path = sock_path
        self._server_sock = srv
        self._frontend_thread = threading.Thread(
            target=self._serve_socket_loop,
            name="ageval-mcp-proxy-sock",
            daemon=True,
        )
        self._frontend_thread.start()

    def _serve_socket_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._server_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            t = threading.Thread(
                target=self._serve_one_socket,
                args=(conn,),
                name="ageval-mcp-proxy-req",
                daemon=True,
            )
            with self._handler_lock:
                self._handlers.add(t)
            t.start()

    def _serve_one_socket(self, conn: socket.socket) -> None:
        try:
            with conn:
                hdr = _recv_exact(conn, 4)
                (size,) = struct.unpack("!I", hdr)
                if size > _MAX_FRAME_BYTES:
                    return
                raw = _recv_exact(conn, size)
                envelope = json.loads(raw.decode("utf-8"))
                reply = self._dispatch_envelope(envelope if isinstance(envelope, dict) else {})
                encoded = json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
                conn.sendall(struct.pack("!I", len(encoded)) + encoded)
        except (OSError, EOFError, ValueError, json.JSONDecodeError):
            return
        finally:
            with self._handler_lock:
                self._handlers.discard(threading.current_thread())

    def _start_rpc_dir_watcher(self) -> None:
        self._frontend_thread = threading.Thread(
            target=self._serve_rpc_dir_loop,
            name="ageval-mcp-proxy-dir",
            daemon=True,
        )
        self._frontend_thread.start()

    def _serve_rpc_dir_loop(self) -> None:
        assert self._rpc_dir is not None
        while not self._stop.is_set():
            for req_path in sorted(self._rpc_dir.glob("req_*.json")):
                req_id = req_path.stem.removeprefix("req_")
                try:
                    raw_text = req_path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    with contextlib.suppress(OSError):
                        req_path.unlink(missing_ok=True)
                    continue
                except OSError:
                    continue
                try:
                    envelope = json.loads(raw_text)
                except json.JSONDecodeError:
                    with contextlib.suppress(OSError):
                        req_path.unlink(missing_ok=True)
                    continue
                with contextlib.suppress(OSError):
                    req_path.unlink(missing_ok=True)
                reply = self._dispatch_envelope(envelope if isinstance(envelope, dict) else {})
                tmp = self._rpc_dir / f".resp_{req_id}.tmp"
                dst = self._rpc_dir / f"resp_{req_id}.json"
                with contextlib.suppress(OSError):
                    tmp.write_text(
                        json.dumps(reply, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    with contextlib.suppress(OSError):
                        tmp.chmod(0o666)
                    tmp.replace(dst)
            self._stop.wait(0.01)

    def _dispatch_envelope(self, envelope: Mapping[str, object]) -> dict[str, object]:
        server = str(envelope.get("server") or "")
        frame = envelope.get("frame")
        if not server or not isinstance(frame, Mapping):
            return {"response": None}
        return {"response": self.handle_jsonrpc(server, frame)}


def _recv_exact(conn: socket.socket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = conn.recv(size - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


__all__ = [
    "MCP_TRANSPORT_UNSUPPORTED",
    "McpHttpClient",
    "McpRecordingProxy",
    "McpSseClient",
    "extract_mcp_text_content",
    "validate_acp_mcp_capabilities",
]
