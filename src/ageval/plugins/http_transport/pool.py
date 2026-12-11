"""Ephemeral httpx client pooling, in-flight scope isolation, socket teardown, and TCP MSS clamp."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import itertools
import json
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, NoReturn

from ageval.model.errors import TransportStall
from ageval.plugins.http_transport.errors import (
    dump_failed_stream,
    is_stream_error_chunk,
    raise_for_http_status,
    raise_protocol_error,
    raise_stream_error,
)
from ageval.plugins.http_transport.sse_anthropic import assemble_messages_from_lines
from ageval.plugins.http_transport.sse_openai import (
    assemble_chat_completion_from_chunks,
    chunk_resets_content_idle,
)
from ageval.plugins.http_transport.stall_watch import ContentIdleWatch, http_timeout_seconds

_MSS_CLAMP_INSTALLED = False
_SSE_TAIL_LINES = 400
_IN_FLIGHT_LOCK = threading.Lock()
_IN_FLIGHT_SCOPE_SEQ = itertools.count(1)


@dataclass
class _InFlightScope:
    ident: int = field(default_factory=lambda: next(_IN_FLIGHT_SCOPE_SEQ))
    clients: set[Any] = field(default_factory=set)
    abandoned: bool = False
    implicit: bool = False


_IN_FLIGHT_SCOPES: dict[int, _InFlightScope] = {}
_IN_FLIGHT_SCOPE: contextvars.ContextVar[_InFlightScope | None] = contextvars.ContextVar(
    "ageval_http_in_flight_scope", default=None
)


def install_tcp_maxseg_clamp(mss: int | None) -> bool:
    """Clamp TCP MSS before connect when a positive ``mss`` is provided."""
    global _MSS_CLAMP_INSTALLED
    if _MSS_CLAMP_INSTALLED or mss is None or mss <= 0:
        return False

    def clamped(
        address: Any, timeout: Any = None, source_address: Any = None, *_a: Any, **_kw: Any
    ) -> socket.socket:
        last_error: OSError | None = None
        for fam, kind, proto, _, addr in socket.getaddrinfo(
            address[0], address[1], 0, socket.SOCK_STREAM
        ):
            sock = socket.socket(fam, kind, proto)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, mss)
                if timeout is not None:
                    sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(addr)
            except OSError as exc:
                last_error = exc
                sock.close()
            else:
                return sock
        raise last_error or OSError("create_connection failed")

    socket.create_connection = clamped  # type: ignore[assignment]
    _MSS_CLAMP_INSTALLED = True
    return True


def current_inflight_scope() -> int | None:
    scope = _IN_FLIGHT_SCOPE.get()
    return scope.ident if scope is not None else None


@contextlib.contextmanager
def inflight_scope() -> Iterator[int]:
    """Isolate in-flight HTTP clients for one attempt."""
    scope = _InFlightScope()
    reset = _IN_FLIGHT_SCOPE.set(scope)
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT_SCOPES[scope.ident] = scope
    try:
        yield scope.ident
    finally:
        _IN_FLIGHT_SCOPE.reset(reset)
        with _IN_FLIGHT_LOCK:
            scope.abandoned = True
            if not scope.clients:
                _IN_FLIGHT_SCOPES.pop(scope.ident, None)


def _unwrap_http_client(client: Any) -> Any:
    if type(client).__name__ == "Client" and getattr(client, "_transport", None) is not None:
        return client
    for attr in ("http_client", "_client", "client"):
        if (found := getattr(client, attr, None)) is not None:
            return found
    return None


def iter_httpx_pools(client: Any) -> list[Any]:
    """Collect httpx/httpcore pool objects under an OpenAI or httpx client."""
    http = _unwrap_http_client(client)
    if http is None:
        return []
    transports = [t for t in (getattr(http, "_transport", None),) if t is not None]
    if isinstance(mounts := getattr(http, "_mounts", None), dict):
        transports.extend(m for m in mounts.values() if m is not None)
    pools: list[Any] = []
    seen: set[int] = set()
    for transport in transports:
        if (pool := getattr(transport, "_pool", None)) is not None and id(pool) not in seen:
            seen.add(id(pool))
            pools.append(pool)
    return pools


def _shutdown_pool_sockets(pool: Any) -> None:
    conns = list(getattr(pool, "_connections", None) or [])
    with contextlib.suppress(TypeError, AttributeError):
        for conn in getattr(pool, "connections", None) or []:
            if conn not in conns:
                conns.append(conn)
    for conn in conns:
        stream = getattr(getattr(conn, "_connection", None) or conn, "_network_stream", None)
        if (sock := getattr(stream, "_sock", None)) is None:
            continue
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            sock.close()


def close_http_client(client: Any) -> None:
    """Best-effort close of an OpenAI / httpx / LiteLLM HTTPHandler client."""
    if client is None:
        return
    for pool in iter_httpx_pools(client):
        _shutdown_pool_sockets(pool)
    http = (
        getattr(client, "_client", None)
        or getattr(client, "http_client", None)
        or getattr(client, "client", None)
    )
    transport = getattr(http, "_transport", None) if http is not None else None
    targets = (
        client,
        getattr(client, "http_client", None),
        getattr(client, "_client", None),
        getattr(client, "client", None),
        transport,
        getattr(transport, "_pool", None) if transport is not None else None,
    )
    seen: set[int] = set()
    for target in targets:
        if target is None or id(target) in seen:
            continue
        seen.add(id(target))
        closer = getattr(target, "close", None) or getattr(target, "aclose", None)
        if not callable(closer):
            continue
        try:
            result = closer()
        except (OSError, RuntimeError, ValueError, TypeError):
            continue
        if inspect.isawaitable(result) and callable(coro_close := getattr(result, "close", None)):
            with contextlib.suppress(OSError, RuntimeError, AttributeError):
                coro_close()


def register_in_flight_client(
    client: Any, *, abandoned_message: str = "http_query_abandoned"
) -> None:
    """Remember an ephemeral client so a watchdog timeout can close its socket."""
    if client is None:
        return
    if (scope := _IN_FLIGHT_SCOPE.get()) is None:
        scope = _InFlightScope(implicit=True)
        _IN_FLIGHT_SCOPE.set(scope)
    with _IN_FLIGHT_LOCK:
        abandoned = scope.abandoned
        if not abandoned:
            scope.clients.add(client)
            _IN_FLIGHT_SCOPES[scope.ident] = scope
    if abandoned:
        close_http_client(client)
        raise TransportStall(abandoned_message, kind="transport")


def unregister_in_flight_client(client: Any) -> None:
    if client is None:
        return
    with _IN_FLIGHT_LOCK:
        if (scope := _IN_FLIGHT_SCOPE.get()) is not None:
            scope.clients.discard(client)
            if not scope.clients:
                _IN_FLIGHT_SCOPES.pop(scope.ident, None)
                if scope.implicit:
                    _IN_FLIGHT_SCOPE.set(None)
            return
        for key in [
            k
            for k, state in _IN_FLIGHT_SCOPES.items()
            if state.clients.discard(client) is None and not state.clients
        ]:
            _IN_FLIGHT_SCOPES.pop(key, None)


def pop_in_flight_clients(scope: int | None = None, *, abandon: bool = False) -> list[Any]:
    """Take this scope's in-flight clients now; optionally mark the scope abandoned."""
    current = _IN_FLIGHT_SCOPE.get()
    with _IN_FLIGHT_LOCK:
        state = current
        if scope is not None and (state is None or state.ident != scope):
            state = _IN_FLIGHT_SCOPES.get(scope)
        if state is None:
            return []
        if abandon:
            state.abandoned = True
            if state is current and state.implicit:
                _IN_FLIGHT_SCOPE.set(None)
        clients = list(state.clients)
        state.clients.clear()
        _IN_FLIGHT_SCOPES.pop(state.ident, None)
        return clients


def endpoint_url(api_base: str | None, suffix: str, *, label: str = "endpoint") -> str:
    base = (api_base or "").rstrip("/")
    if not base:
        msg = f"{label} requires api_base"
        raise ValueError(msg)
    return f"{base}/{suffix}"


def build_bearer_headers(
    api_key: str | None,
    extra_headers: dict[str, str] | None = None,
    *,
    base: dict[str, str] | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json", "Connection": "close"}
    if base:
        headers.update(base)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(
            {k: v for k, v in extra_headers.items() if isinstance(k, str) and isinstance(v, str)}
        )
        headers.setdefault("Connection", "close")
    return headers


def flush_litellm_cache(close_fn: Callable[[Any], None] = close_http_client) -> None:
    """Best-effort teardown of LiteLLM's process-wide cached HTTP clients."""
    if (litellm := sys.modules.get("litellm")) is None:
        return
    for attr in ("client_session", "aclient_session"):
        if (session := getattr(litellm, attr, None)) is not None:
            close_fn(session)
            with contextlib.suppress(AttributeError, TypeError):
                setattr(litellm, attr, None)
    if (cache := getattr(litellm, "in_memory_llm_clients_cache", None)) is None:
        return
    if isinstance(cached := getattr(cache, "cache_dict", None), dict):
        for client in list(cached.values()):
            close_fn(client)
    for method in ("flush_cache", "clear"):
        if callable(fn := getattr(cache, method, None)):
            with contextlib.suppress(OSError, RuntimeError, TypeError, AttributeError, ValueError):
                fn()
            return


def client_timeout(timeout: float | None, *, prefix: str = "http") -> tuple[Any, float]:
    import httpx

    value = http_timeout_seconds(timeout, prefix=prefix)
    return httpx.Timeout(value, connect=min(30.0, value)), value


def make_ephemeral_httpx_client(
    timeout: float | None, *, max_connections: int = 10, prefix: str = "http"
) -> tuple[Any, float]:
    import httpx

    http_timeout, timeout_s = client_timeout(timeout, prefix=prefix)
    return (
        httpx.Client(
            limits=httpx.Limits(max_keepalive_connections=0, max_connections=max_connections),
            timeout=http_timeout,
            follow_redirects=True,
            headers={"Connection": "close"},
        ),
        timeout_s,
    )


def make_ephemeral_openai_client(
    *, api_key: str | None, api_base: str | None, timeout: float | None, prefix: str = "http"
) -> Any:
    from openai import OpenAI

    http, timeout_s = make_ephemeral_httpx_client(timeout, max_connections=20, prefix=prefix)
    return OpenAI(
        api_key=api_key,
        base_url=api_base,
        http_client=http,
        timeout=timeout_s,
        max_retries=0,
        default_headers={"Connection": "close"},
    )


def reraise_httpx_transport(exc: BaseException) -> NoReturn:
    import httpx

    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        msg = f"{type(exc).__name__}:{exc}"
        raise TransportStall(msg, kind="transport") from exc
    raise exc


def _check_httpx_status(response: Any, prefix: str, *, streamed: bool = False) -> None:
    import httpx

    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        resp = exc.response
        body = ""
        if resp is not None:
            if streamed:
                with contextlib.suppress(httpx.HTTPError):
                    body = (resp.read() or b"").decode("utf-8", "replace")
            else:
                body = resp.text or ""
        status = resp.status_code if resp is not None else None
        raise_for_http_status(prefix, status, body[:800], cause=exc)


def httpx_post_json(
    client: Any, url: str, headers: dict[str, str], body_bytes: bytes, *, prefix: str
) -> dict[str, Any]:
    response = client.post(url, headers=headers, content=body_bytes)
    _check_httpx_status(response, prefix)
    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise_protocol_error(f"{prefix}_bad_json:{response.text[:400]}", exc)
    if not isinstance(data, dict):
        raise_protocol_error(f"{prefix}_not_object:{type(data).__name__}")
    return data


def httpx_stream_messages_sse(
    client: Any,
    url: str,
    headers: dict[str, str],
    body_bytes: bytes,
    *,
    prefix: str = "messages_http",
) -> dict[str, object]:
    with client.stream("POST", url, headers=headers, content=body_bytes) as response:
        _check_httpx_status(response, prefix, streamed=True)
        return assemble_messages_from_lines(response.iter_lines())


def _raise_stall(message: str, *, kind: str) -> NoReturn:
    raise TransportStall(message, kind=kind)


def httpx_stream_chat_sse(
    client: Any,
    url: str,
    headers: dict[str, str],
    body_bytes: bytes,
    *,
    timeout_s: float,
    close_client: Callable[[Any], None] = close_http_client,
    sentinels: Iterable[str] = (),
    sse_dump_dir: str | None = None,
    on_ttfb: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """POST OpenAI Chat Completions SSE via httpx with content-idle watch and failure dumps."""
    t0 = time.perf_counter()
    ttfb_reported = saw_done = saw_choices = False
    chunks: list[dict[str, Any]] = []
    event: str | None = None
    stream_tail: deque[str] = deque(maxlen=_SSE_TAIL_LINES)
    stream_idle = ContentIdleWatch(lambda: close_client(client), timeout_s)
    try:
        with client.stream("POST", url, headers=headers, content=body_bytes) as response:
            try:
                if response.status_code >= 400:
                    err_body = (response.read() or b"").decode("utf-8", "replace")[:800]
                    raise_for_http_status("chat_http", response.status_code, err_body)
                stream_idle.start()
                for line in response.iter_lines():
                    if not stream_idle.observe_open():
                        _raise_stall("chat_http_content_idle", kind="timeout")
                    if not line:
                        event = None
                        continue
                    stream_tail.append(line)
                    if not ttfb_reported:
                        ttfb_reported = True
                        if on_ttfb is not None:
                            on_ttfb(time.perf_counter() - t0)
                    if line.startswith("event:"):
                        event = line[6:].strip() or None
                        continue
                    if not line.startswith("data:") or not (data_s := line[5:].strip()):
                        continue
                    if data_s == "[DONE]":
                        saw_done = True
                        break
                    try:
                        obj = json.loads(data_s)
                    except json.JSONDecodeError as exc:
                        raise_protocol_error(f"chat_http_bad_json:{data_s[:400]}", exc)
                    if not isinstance(obj, dict):
                        raise_protocol_error(f"chat_http_stream_not_object:{type(obj).__name__}")
                    if is_stream_error_chunk(obj, event):
                        dump_failed_stream(
                            sse_dump_dir, "stream_error", stream_tail, sentinels=sentinels
                        )
                        raise_stream_error("chat_http_stream_error", obj, sentinels=sentinels)
                    saw_choices = saw_choices or (
                        isinstance(obj.get("choices"), list) and bool(obj["choices"])
                    )
                    if chunk_resets_content_idle(obj):
                        stream_idle.touch()
                    chunks.append(obj)
            finally:
                stream_idle.stop()
        if stream_idle.fired():
            _raise_stall("chat_http_content_idle", kind="timeout")
        if not chunks:
            raise_protocol_error("chat_http_stream_empty")
        if not saw_done:
            dump_failed_stream(sse_dump_dir, "stream_incomplete", stream_tail, sentinels=sentinels)
            _raise_stall("chat_http_stream_incomplete", kind="transport")
        if not saw_choices:
            dump_failed_stream(sse_dump_dir, "stream_no_choices", stream_tail, sentinels=sentinels)
            _raise_stall("chat_http_stream_no_choices", kind="upstream_stream_error")
        return assemble_chat_completion_from_chunks(chunks)
    except Exception as exc:  # noqa: BLE001 — reraise_httpx_transport always raises
        if stream_idle.fired():
            dump_failed_stream(sse_dump_dir, "content_idle", stream_tail, sentinels=sentinels)
            if isinstance(exc, TransportStall) and exc.message == "chat_http_content_idle":
                raise
            raise TransportStall("chat_http_content_idle", kind="timeout") from exc
        reraise_httpx_transport(exc)
