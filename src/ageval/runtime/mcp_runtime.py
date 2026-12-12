"""Attempt-scoped MCP server lifecycle manager.

Starts declared box-local MCP servers during the ``environment`` phase (with
zero access to ``evaluation/`` gold), resolves ``${ENV_NAME}`` locators strictly
in memory, flushes/stops servers cleanly at ``seal_run`` before workspace
artifact harvest and gold upload, and guarantees teardown in ``cleanup``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import IO, cast

from ageval.config.env_refs import expand_env_template
from ageval.environments.protocol import EnvironmentFailure, EnvironmentProvider, StdioTransport

MCP_PROTOCOL_VERSION = "2024-11-05"
_INIT_TIMEOUT_SECONDS = 30.0
_STOP_GRACE_SECONDS = 3.0


class McpTransportError(RuntimeError):
    """MCP stdio or HTTP/SSE transport failure."""


class McpRpcError(RuntimeError):
    """JSON-RPC error returned by an upstream MCP server."""

    def __init__(self, code: int | None, message: str, data: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def unwrap_jsonrpc_result(msg: Mapping[str, object]) -> dict[str, object]:
    """Return the JSON-RPC ``result`` mapping or raise ``McpRpcError``."""
    err = msg.get("error")
    if err is not None:
        if isinstance(err, dict):
            code = err.get("code")
            raise McpRpcError(
                code if isinstance(code, int) else None,
                str(err.get("message") or "mcp error"),
                err.get("data"),
            )
        raise McpRpcError(None, str(err))
    result = msg.get("result")
    return dict(result) if isinstance(result, dict) else {}


class McpStdioClient:
    """Thread-safe NDJSON JSON-RPC client speaking MCP over a ``StdioTransport``."""

    def __init__(self, pipe: StdioTransport, *, name: str) -> None:
        self._pipe = pipe
        self._name = name
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, Queue[dict[str, object]]] = {}
        self._closed = False
        self._eof = False
        self._reader = threading.Thread(
            target=self._read_loop,
            name=f"ageval-mcp-out-{name}",
            daemon=True,
        )
        self._err_tail: list[str] = []
        self._stderr_reader = threading.Thread(
            target=self._drain_stderr,
            name=f"ageval-mcp-err-{name}",
            daemon=True,
        )
        self._reader.start()
        self._stderr_reader.start()

    def request(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, object]:
        if self._closed or self._eof:
            msg_err = f"mcp server {self._name!r} pipe is closed"
            raise McpTransportError(msg_err)
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            inbox: Queue[dict[str, object]] = Queue()
            self._pending[req_id] = inbox
        frame: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = dict(params)
        try:
            self._send(frame)
            try:
                msg = inbox.get(timeout=max(0.5, float(timeout)))
            except Empty as exc:
                err_msg = f"mcp server {self._name!r} timed out on {method}"
                raise TimeoutError(err_msg) from exc
        finally:
            with self._lock:
                self._pending.pop(req_id, None)
        if msg.get("__eof__") is True:
            tail = "".join(self._err_tail)[-400:]
            eof_msg = f"mcp server {self._name!r} exited before responding to {method}" + (
                f": {tail}" if tail else ""
            )
            raise McpTransportError(eof_msg)
        return unwrap_jsonrpc_result(msg)

    def notify(self, method: str, params: Mapping[str, object] | None = None) -> None:
        if self._closed or self._eof:
            return
        frame: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            frame["params"] = dict(params)
        self._send(frame)

    def initialize(self, *, timeout: float = _INIT_TIMEOUT_SECONDS) -> dict[str, object]:
        result = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ageval-mcp-proxy", "version": "1"},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized", {})
        return result

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        stdin = cast(IO[bytes] | None, self._pipe.stdin)
        if stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                stdin.close()
        exited = self._pipe.wait(timeout=_STOP_GRACE_SECONDS)
        if exited is None:
            with contextlib.suppress(OSError, RuntimeError):
                self._pipe.terminate()
            with contextlib.suppress(OSError, RuntimeError):
                self._pipe.wait(timeout=2.0)
        self._wake_pending()

    def _send(self, frame: Mapping[str, object]) -> None:
        stdin = cast(IO[bytes] | None, self._pipe.stdin)
        if stdin is None:
            err_msg = f"mcp server {self._name!r} has no stdin"
            raise McpTransportError(err_msg)
        raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        with self._write_lock:
            stdin.write(raw)
            stdin.flush()

    def _read_loop(self) -> None:
        stdout = cast(IO[bytes] | None, self._pipe.stdout)
        if stdout is None:
            self._eof = True
            self._wake_pending()
            return
        try:
            while True:
                line = stdout.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                if isinstance(msg_id, int) and not isinstance(msg_id, bool):
                    with self._lock:
                        inbox = self._pending.get(msg_id)
                    if inbox is not None:
                        inbox.put(msg)
        except (OSError, ValueError):
            pass
        finally:
            self._eof = True
            self._wake_pending()

    def _drain_stderr(self) -> None:
        stderr = cast(IO[bytes] | None, self._pipe.stderr)
        if stderr is None:
            return
        try:
            while True:
                chunk = stderr.read(4096)
                if not chunk:
                    break
                self._err_tail.append(chunk.decode("utf-8", errors="replace"))
                if len(self._err_tail) > 16:
                    del self._err_tail[:-16]
        except (OSError, ValueError):
            pass

    def _wake_pending(self) -> None:
        with self._lock:
            waiters = list(self._pending.values())
        for inbox in waiters:
            inbox.put({"__eof__": True})


@dataclass
class McpServerHandle:
    """Resolved runtime state for one declared MCP server (secrets in memory only)."""

    name: str
    transport: str
    resettable: bool
    direct: bool = False
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    version: str | None = None
    digest: str | None = None
    resolved_env: dict[str, str] = field(default_factory=dict)
    resolved_headers: dict[str, str] = field(default_factory=dict)
    client: McpStdioClient | None = None
    server_version: str | None = None
    stopped: bool = False


class McpRuntimeManager:
    """Owns Attempt-scoped MCP servers, proxy teardown hooks, and secret sentinels."""

    def __init__(self) -> None:
        self.servers: dict[str, McpServerHandle] = {}
        self.sentinels: tuple[str, ...] = ()
        self.sealed: bool = False
        self.stopped: bool = False
        self.proxy: object = None
        self._teardown_hooks: list[Callable[[], Awaitable[None] | None]] = []

    def register_teardown(self, hook: Callable[[], Awaitable[None] | None]) -> None:
        """Register an auxiliary teardown callback (e.g. proxy listener cleanup)."""
        self._teardown_hooks.append(hook)

    async def start(
        self,
        host: EnvironmentProvider,
        *,
        server_specs: Sequence[Mapping[str, object]],
        environ: Mapping[str, str] | None = None,
    ) -> None:
        """Resolve locators in memory and start declared box-local stdio MCP servers."""
        sentinels: list[str] = []
        handles: list[McpServerHandle] = []
        for idx, raw in enumerate(server_specs):
            name = str(raw.get("name") or "").strip()
            transport = str(raw.get("transport") or "").strip().lower()
            resolved_env: dict[str, str] = {}
            raw_env = raw.get("env")
            if isinstance(raw_env, Mapping):
                for key, val in raw_env.items():
                    expanded, secrets = expand_env_template(
                        str(val),
                        environ=environ,
                        location=f"/mcp_servers/{idx}/env/{key}",
                    )
                    resolved_env[str(key)] = expanded
                    sentinels.extend(secrets)
            resolved_headers: dict[str, str] = {}
            raw_headers = raw.get("headers")
            if isinstance(raw_headers, Mapping):
                for key, val in raw_headers.items():
                    expanded, secrets = expand_env_template(
                        str(val),
                        environ=environ,
                        location=f"/mcp_servers/{idx}/headers/{key}",
                    )
                    resolved_headers[str(key)] = expanded
                    sentinels.extend(secrets)
            raw_args = raw.get("args")
            args = tuple(str(a) for a in raw_args) if isinstance(raw_args, list | tuple) else ()
            raw_version = raw.get("version")
            version = str(raw_version) if isinstance(raw_version, str) and raw_version else None
            raw_digest = raw.get("digest")
            digest = str(raw_digest) if isinstance(raw_digest, str) and raw_digest else None
            raw_cmd = raw.get("command")
            command = str(raw_cmd) if isinstance(raw_cmd, str) and raw_cmd else None
            raw_url = raw.get("url")
            url = str(raw_url) if isinstance(raw_url, str) and raw_url else None
            handles.append(
                McpServerHandle(
                    name=name,
                    transport=transport,
                    resettable=bool(raw.get("resettable", True)),
                    direct=bool(raw.get("direct", False)),
                    command=command,
                    args=args,
                    url=url,
                    version=version,
                    digest=digest,
                    resolved_env=resolved_env,
                    resolved_headers=resolved_headers,
                    server_version=version or digest,
                )
            )
        self.sentinels = tuple(dict.fromkeys(s for s in sentinels if s))

        placement = host.placement()
        try:
            for handle in handles:
                self.servers[handle.name] = handle
                if handle.transport == "stdio":
                    await self._start_stdio(host, placement=placement, handle=handle)
        except Exception as exc:
            await self.stop()
            if isinstance(exc, EnvironmentFailure):
                raise
            raise EnvironmentFailure(
                "mcp_server_start_failed",
                f"failed to start MCP server: {exc}",
            ) from exc

    async def _start_stdio(
        self,
        host: EnvironmentProvider,
        *,
        placement: object,
        handle: McpServerHandle,
    ) -> None:
        assert handle.command is not None
        argv = [handle.command, *handle.args]
        pipe = await host.attach_stdio(
            argv,
            placement=placement,  # type: ignore[arg-type]
            env=handle.resolved_env or None,
        )
        client = McpStdioClient(pipe, name=handle.name)
        handle.client = client
        init_result = await asyncio.to_thread(client.initialize)
        server_info = init_result.get("serverInfo")
        if isinstance(server_info, dict):
            ver = server_info.get("version")
            if isinstance(ver, str) and ver.strip():
                handle.server_version = ver.strip()

    async def seal_run(self) -> list[str]:
        """Stop/flush managed MCP servers before artifact harvest and gold upload."""
        if self.sealed:
            return []
        self.sealed = True
        errors: list[str] = []
        for hook in list(self._teardown_hooks):
            try:
                res = hook()
                if res is not None:
                    await res
            except Exception as exc:  # noqa: BLE001 — collect teardown errors
                errors.append(f"mcp_hook: {type(exc).__name__}: {exc}")
        self._teardown_hooks.clear()
        for handle in self.servers.values():
            if handle.stopped:
                continue
            handle.stopped = True
            if handle.client is not None:
                try:
                    await asyncio.to_thread(handle.client.close)
                except Exception as exc:  # noqa: BLE001 — collect teardown errors
                    errors.append(f"mcp[{handle.name}]: {type(exc).__name__}: {exc}")
        return errors

    async def stop(self) -> list[str]:
        """Guaranteed idempotent teardown called from ``cleanup``."""
        if self.stopped:
            return []
        self.stopped = True
        return await self.seal_run()


__all__ = [
    "MCP_PROTOCOL_VERSION",
    "McpRpcError",
    "McpRuntimeManager",
    "McpServerHandle",
    "McpStdioClient",
    "McpTransportError",
    "unwrap_jsonrpc_result",
]
