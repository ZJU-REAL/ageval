"""Ephemeral HTTP clients for miniswe LLM calls.

LiteLLM caches OpenAI / custom httpx clients in ``in_memory_llm_clients_cache``
and reuses keep-alive sockets across turns. Against sticky LiteLLM gateways
that leaves ESTAB connections with a large Send-Q stuck in
``_receive_response_headers``. Direct one-shot httpx POSTs of the same body
succeed; the hung path is the cached keep-alive client.

Chat Completions: **do not** call ``litellm.completion`` for suite runs.
``litellm`` → OpenAI SDK can sit in ``_receive_response_headers`` past the
forced ``timeout=`` / Future watchdog (attempt_1c23ff53: ~4.5 min, no
``upstream_stall``). POST directly to ``{api_base}/chat/completions`` with an
ephemeral httpx client — same pattern as the Responses path.

Responses API: **do not** call ``litellm.responses`` (its ``HTTPHandler`` pool
keep-alives and ``client=`` injection mis-routes). POST directly to
``{api_base}/responses`` with an ephemeral httpx client — same wire shape as
``curl_responses_tools_ok.sh``.
"""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import itertools
import json
import sys
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, NoReturn

from ageval.evidence.activity import chat_messages_for_wire
from ageval.model.errors import (
    ModelConfigError,
    ProtocolError,
    TransportStall,
    http_body_is_transient_unavailable,
    http_status_is_config_error,
)


def _install_tcp_maxseg_clamp() -> None:
    """Clamp TCP MSS before connect when AGEVAL_TCP_MAXSEG is set.

    A PMTU blackhole (DF packets dropped, ICMP blocked) stalls multi-segment
    POST bodies while small requests still succeed. Setting TCP_MAXSEG before
    connect keeps each segment under the path MTU.
    """
    import os
    import socket

    global _MSS_CLAMP_INSTALLED
    raw = os.environ.get("AGEVAL_TCP_MAXSEG", "").strip()
    if not raw or _MSS_CLAMP_INSTALLED:
        return
    try:
        mss = int(raw)
    except ValueError:
        return
    if mss <= 0:
        return

    def clamped(address, timeout=None, source_address=None, *args, **kwargs):
        host, port = address[0], address[1]
        last_error: OSError | None = None
        for family, kind, proto, _, sockaddr in socket.getaddrinfo(
            host, port, 0, socket.SOCK_STREAM
        ):
            sock = socket.socket(family, kind, proto)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, mss)
                if timeout is not None:
                    sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
            except OSError as exc:
                last_error = exc
                sock.close()
            else:
                return sock
        raise last_error or OSError("create_connection failed")

    socket.create_connection = clamped  # type: ignore[assignment]
    _MSS_CLAMP_INSTALLED = True


_MSS_CLAMP_INSTALLED = False
_install_tcp_maxseg_clamp()

# Ephemeral OpenAI/httpx clients must be tracked per query, not process-wide.
# A global in-flight set meant any task's recycle/start/finally would
# ``SHUT_RDWR`` every other task's live stream (EBADF / incomplete chunked read).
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
    "miniswe_in_flight_scope", default=None
)


def current_inflight_scope() -> int | None:
    scope = _IN_FLIGHT_SCOPE.get()
    return scope.ident if scope is not None else None


@contextlib.contextmanager
def inflight_scope() -> Iterator[int]:
    """Isolate in-flight HTTP clients for one attempt.

    A stall retry enters a new scope. A closer that still holds the previous
    scope id must not see the next attempt's client.
    """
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


def _iter_httpx_pools(client: Any) -> list[Any]:
    """Collect httpx/httpcore pool objects under an OpenAI / httpx client."""
    pools: list[Any] = []
    http = (
        client
        if type(client).__name__ == "Client" and getattr(client, "_transport", None) is not None
        else None
    )
    if http is None:
        http = (
            getattr(client, "http_client", None)
            or getattr(client, "_client", None)
            or getattr(client, "client", None)
        )
    if http is None:
        return pools
    transport = getattr(http, "_transport", None)
    if transport is not None:
        pool = getattr(transport, "_pool", None)
        if pool is not None:
            pools.append(pool)
    return pools


def _shutdown_pool_sockets(pool: Any) -> None:
    """``SHUT_RDWR`` every live socket in an httpcore pool.

    ``httpx.Client.close()`` / ``pool.close()`` often returns without waking a
    thread blocked in ``_receive_response_headers`` (ESTAB, Send-Q=0) — both
    chat and responses (``post_responses_api``) hit this. Forcing
    ``socket.shutdown(SHUT_RDWR)`` unblocks that recv immediately so the
    Future watchdog can abandon instead of wedging until SIGTERM / FORCE_CLEAR
    (boa attempt_06c64f5f: kill_in_flight present, plain close did not break
    sticky recv, ≥22min with no TimeoutError reaching the suite log).
    """
    import socket as _socket

    conns = list(getattr(pool, "_connections", None) or [])
    # Public accessor (httpcore 1.x); same objects, but keep if _connections empty.
    try:
        extra = list(getattr(pool, "connections", None) or [])
    except (TypeError, AttributeError):
        extra = []
    for conn in extra:
        if conn not in conns:
            conns.append(conn)
    for conn in conns:
        inner = getattr(conn, "_connection", None) or conn
        stream = getattr(inner, "_network_stream", None)
        if stream is None:
            continue
        sock = getattr(stream, "_sock", None)
        if sock is None:
            continue
        # A socket already closed by the peer is not a stall failure.
        with contextlib.suppress(OSError):
            sock.shutdown(_socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            sock.close()


def close_llm_client(client: Any) -> None:
    """Best-effort close of an OpenAI / httpx / LiteLLM HTTPHandler client.

    Prefers ``socket.shutdown(SHUT_RDWR)`` on in-flight httpcore sockets before
    ``close()`` — plain ``close()`` does not reliably unblock
    ``_receive_response_headers``.
    """
    if client is None:
        return
    for pool in _iter_httpx_pools(client):
        _shutdown_pool_sockets(pool)
    targets: list[Any] = [
        client,
        getattr(client, "http_client", None),
        getattr(client, "_client", None),
        # litellm.llms.custom_httpx.http_handler.HTTPHandler wraps ``.client``.
        getattr(client, "client", None),
    ]
    http = (
        getattr(client, "_client", None)
        or getattr(client, "http_client", None)
        or getattr(client, "client", None)
    )
    if http is not None:
        targets.append(getattr(http, "_transport", None))
        transport = getattr(http, "_transport", None)
        if transport is not None:
            targets.append(getattr(transport, "_pool", None))
    seen: set[int] = set()
    for target in targets:
        if target is None:
            continue
        ident = id(target)
        if ident in seen:
            continue
        seen.add(ident)
        closer = getattr(target, "close", None) or getattr(target, "aclose", None)
        if not callable(closer):
            continue
        try:
            result = closer()
        except (OSError, RuntimeError, ValueError, TypeError):
            continue
        if inspect.isawaitable(result):
            with contextlib.suppress(OSError, RuntimeError, AttributeError):
                result.close()


def register_in_flight_client(client: Any) -> None:
    """Remember an ephemeral client so a watchdog timeout can close its socket."""
    if client is None:
        return
    scope = _IN_FLIGHT_SCOPE.get()
    if scope is None:
        # Direct call without wrap_model_query: give this context its own scope
        # so a later recycle cannot treat it as a process-global set.
        scope = _InFlightScope(implicit=True)
        _IN_FLIGHT_SCOPE.set(scope)
    with _IN_FLIGHT_LOCK:
        abandoned = scope.abandoned
        if not abandoned:
            scope.clients.add(client)
            _IN_FLIGHT_SCOPES[scope.ident] = scope
    if abandoned:
        close_llm_client(client)
        raise TransportStall("miniswe_query_abandoned", kind="transport")


def unregister_in_flight_client(client: Any) -> None:
    if client is None:
        return
    with _IN_FLIGHT_LOCK:
        scope = _IN_FLIGHT_SCOPE.get()
        if scope is not None:
            scope.clients.discard(client)
            if not scope.clients:
                _IN_FLIGHT_SCOPES.pop(scope.ident, None)
                if scope.implicit:
                    _IN_FLIGHT_SCOPE.set(None)
            return
        empty: list[int] = []
        for key, state in _IN_FLIGHT_SCOPES.items():
            state.clients.discard(client)
            if not state.clients:
                empty.append(key)
        for key in empty:
            _IN_FLIGHT_SCOPES.pop(key, None)


def pop_in_flight_clients(scope: int | None = None, *, abandon: bool = False) -> list[Any]:
    """Take this scope's in-flight clients now.

    A later pop of the same scope does not see clients registered after this
    call. ``abandon=True`` also rejects later registration in this scope,
    including in a worker that has not finished creating its client yet.
    The shared scope state stays in that worker's copied context.
    """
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
                # Direct callers can start another query; a copied worker context
                # still holds this abandoned state and rejects late registration.
                _IN_FLIGHT_SCOPE.set(None)
        clients = list(state.clients)
        state.clients.clear()
        _IN_FLIGHT_SCOPES.pop(state.ident, None)
        return clients


def kill_in_flight_llm_clients(scope: int | None = None) -> None:
    """Close in-flight ephemeral clients for one query scope only.

    ``scope=None`` uses the current context scope. If there is no current
    scope, this is a no-op for ephemeral clients — it must not close every
    in-flight socket in the process. Safe to call from another thread when
    the target ``scope`` is passed explicitly, but a delayed caller should
    ``pop_in_flight_clients`` on the requesting thread and close only that
    snapshot. A late pop can close a newer retry client.
    """
    for client in pop_in_flight_clients(scope=scope):
        close_llm_client(client)


def recycle_llm_clients(scope: int | None = None) -> None:
    """Drop this query's in-flight sockets, then flush LiteLLM's client cache.

    Gateway hangs often leave a keep-alive socket ESTAB / CLOSE-WAIT with no
    response bytes (large Send-Q). Retrying on the same client reuses that
    sticky connection; closing + flushing forces a new TCP handshake.

    In-flight ephemeral ``client=`` instances are closed only for ``scope``
    (or the current context scope). Concurrent queries keep their sockets.
    The LiteLLM cache flush stays process-wide and runs only on this
    synchronous path, before a retry opens a new client. The delayed
    ``_recycle_async`` path must not call this function: closing cached
    sessions later can shut a socket the next attempt just opened.
    The suite chat path uses ephemeral httpx and does not share those
    cached sockets.
    """
    kill_in_flight_llm_clients(scope=scope)
    try:
        import litellm
    except ImportError:
        return
    for attr in ("client_session", "aclient_session"):
        session = getattr(litellm, attr, None)
        if session is not None:
            close_llm_client(session)
            with contextlib.suppress(AttributeError, TypeError):
                setattr(litellm, attr, None)
    cache = getattr(litellm, "in_memory_llm_clients_cache", None)
    if cache is None:
        return
    cached = getattr(cache, "cache_dict", None)
    if isinstance(cached, dict):
        for client in list(cached.values()):
            close_llm_client(client)
    flush = getattr(cache, "flush_cache", None)
    if callable(flush):
        with contextlib.suppress(OSError, RuntimeError, TypeError, AttributeError, ValueError):
            flush()
        return
    clear = getattr(cache, "clear", None)
    if callable(clear):
        with contextlib.suppress(OSError, RuntimeError, TypeError, AttributeError, ValueError):
            clear()
        return


def raise_for_http_status(
    prefix: str,
    status: int | None,
    body: str,
    *,
    cause: BaseException | None = None,
) -> NoReturn:
    """Raise ``ModelConfigError`` for a non-retryable 4xx, else ``TransportStall``.

    A 4xx whose body reports momentary upstream shortage (``无可用token`` and
    friends) is repeatable, so it stalls instead of sealing the attempt.
    """
    code = status if status is not None else "?"
    message = f"{prefix}_{code}:{body}"
    if (
        status is not None
        and http_status_is_config_error(status)
        and not http_body_is_transient_unavailable(body)
    ):
        raise ModelConfigError(message) from cause
    raise TransportStall(message, kind="http") from cause


def _incomplete_chat_stream() -> NoReturn:
    """A chat SSE body ended before ``data: [DONE]``."""
    raise TransportStall("chat_http_stream_incomplete", kind="transport")


# Raw SSE kept for a failure dump: the tail of the stream, bounded.
_SSE_TAIL_LINES = 400
_SSE_DUMP_MAX_BYTES = 64 * 1024
_SSE_DUMP_MAX_FILES = 50
_SSE_DUMP_SUBDIR = "miniswe-sse-failures"
_STREAM_ERROR_FIELDS: tuple[tuple[str, int], ...] = (
    ("type", 128),
    ("code", 128),
    ("status_code", 16),
    ("message", 500),
)


def _redact(value: str, *, limit: int, sentinels: Iterable[str] = ()) -> str:
    """Shared secret/URL redaction plus the exact credentials of this request."""
    from ageval.evidence.redaction import redact_text
    from ageval.plugins.http_stream import redact_provider_text

    keep = [s for s in sentinels if isinstance(s, str) and len(s) >= 8]
    if keep:
        value = redact_text(value, extra_sentinels=keep)
    return redact_provider_text(value, limit=limit) or ""


def _stream_error_status(details: Mapping[str, Any]) -> int | None:
    for key in ("status_code", "code"):
        raw = details.get(key)
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str) and raw.strip().isdigit():
            return int(raw.strip())
    return None


def stream_error_details(
    obj: Mapping[str, Any], *, sentinels: Iterable[str] = ()
) -> dict[str, str | int]:
    """Allowlisted, redacted fields of an in-stream (or 200-body) error object."""
    nested = obj.get("error")
    sources: list[Mapping[str, Any]] = []
    if isinstance(nested, dict):
        sources.append(nested)
    sources.append(obj)
    details: dict[str, str | int] = {}
    for key, limit in _STREAM_ERROR_FIELDS:
        for source in sources:
            raw = source.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            if isinstance(raw, int):
                details[key] = raw
                break
            if isinstance(raw, str) and raw:
                details[key] = _redact(raw, limit=limit, sentinels=sentinels)
                break
    if not details and isinstance(nested, str) and nested:
        details["message"] = _redact(nested, limit=500, sentinels=sentinels)
    return details


def is_stream_error_chunk(obj: Mapping[str, Any], event: str | None) -> bool:
    """True for an SSE frame that reports an upstream error instead of a delta.

    OpenAI-compatible gateways put ``{"error": {...}}`` in a ``data:`` frame
    once the 200 headers are committed; Anthropic-shaped streams use
    ``event: error`` / ``"type": "error"``. openai-python raises on a truthy
    ``error``; this matches it.
    """
    return bool(obj.get("error")) or event == "error" or obj.get("type") == "error"


def raise_stream_error(
    prefix: str, obj: Mapping[str, Any], *, sentinels: Iterable[str] = ()
) -> NoReturn:
    """Classify an upstream error frame like an HTTP rejection.

    A non-retryable 4xx status → ``ModelConfigError``. Anything else (no
    status, 408/429/499, 5xx, gateway-specific codes) → ``TransportStall`` so the
    parent stall retries the same messages. Never an empty assistant message.
    """
    details = stream_error_details(obj, sentinels=sentinels)
    message = f"{prefix}:{json.dumps(details, ensure_ascii=False, sort_keys=True)}"
    status = _stream_error_status(details)
    if (
        status is not None
        and http_status_is_config_error(status)
        and not http_body_is_transient_unavailable(message)
    ):
        raise ModelConfigError(message)
    raise TransportStall(message, kind="upstream_stream_error")


def _chunk_has_choices(obj: Mapping[str, Any]) -> bool:
    choices = obj.get("choices")
    return isinstance(choices, list) and len(choices) > 0


def _nonempty_text(value: Any) -> bool:
    """True when ``value`` carries text, including nested thinking blocks."""
    if isinstance(value, str):
        return value != ""
    if isinstance(value, list):
        return any(_nonempty_text(item) for item in value)
    if isinstance(value, dict):
        return any(
            _nonempty_text(value.get(key))
            for key in ("text", "content", "thinking", "reasoning", "value")
        )
    return False


def _tool_call_has_token(delta: Mapping[str, Any]) -> bool:
    calls = delta.get("tool_calls")
    if not isinstance(calls, list):
        return False
    for call in calls:
        if not isinstance(call, dict):
            continue
        ident = call.get("id")
        if isinstance(ident, str) and ident != "":
            return True
        function = call.get("function")
        if isinstance(function, dict) and (
            _nonempty_text(function.get("name")) or _nonempty_text(function.get("arguments"))
        ):
            return True
    return False


def _chunk_resets_content_idle(obj: Mapping[str, Any]) -> bool:
    """True when a chat chunk has content, reasoning, or a tool-call fragment.

    Role, finish reason, an empty delta, an index-only tool call, and a
    usage object are not tokens. SSE comments never reach this function.
    """
    choices = obj.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        if any(
            _nonempty_text(delta.get(key))
            for key in ("content", "reasoning", "reasoning_content", "thinking")
        ):
            return True
        if _nonempty_text(delta.get("thinking_blocks")):
            return True
        fields = delta.get("provider_specific_fields")
        if isinstance(fields, dict) and _nonempty_text(fields.get("thinking_blocks")):
            return True
        if _tool_call_has_token(delta):
            return True
    return False


class _ContentIdleWatch:
    """Close ``client`` when no useful chat token arrives within ``seconds``.

    ``Response.iter_lines`` returns only when a line arrives, and httpx restarts
    its read timeout on that line. A comment or an empty delta therefore keeps
    the socket open past the configured budget. This timer closes the socket
    from another thread so the reader wakes even if the next line never comes.
    """

    def __init__(self, client: Any, seconds: float) -> None:
        self._client = client
        self._seconds = seconds
        self._cond = threading.Condition()
        self._deadline = 0.0
        self._started = False
        self._stop = False
        self._expired = False
        # Last in-loop check saw the budget still open. ``stop`` keeps that
        # decision so a slow ``response.close()`` cannot relabel a finished body.
        self._seen_open = False
        self._settled = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._cond:
            if self._started:
                return
            self._started = True
            self._deadline = time.monotonic() + self._seconds
            self._thread = threading.Thread(
                target=self._run,
                name="miniswe-content-idle",
                daemon=True,
            )
            self._thread.start()

    def touch(self) -> None:
        with self._cond:
            if self._stop or self._expired or self._settled or not self._started:
                return
            self._deadline = time.monotonic() + self._seconds
            self._cond.notify()

    def observe_open(self) -> bool:
        """True when this line is still inside the budget. Remembers that fact."""
        with self._cond:
            if not self._started or self._expired or self._settled:
                return False
            if time.monotonic() >= self._deadline:
                return False
            self._seen_open = True
            return True

    def fired(self) -> bool:
        with self._cond:
            return self._expired and not self._settled

    def stop(self) -> None:
        """Stop the timer before the response body is closed, then join it."""
        thread: threading.Thread | None
        with self._cond:
            self._stop = True
            if not self._expired:
                if self._seen_open and time.monotonic() < self._deadline:
                    self._settled = True
                elif self._started and time.monotonic() >= self._deadline:
                    # No line was accepted in time, and the timer has not
                    # published expiry yet (a socket read timeout woke the
                    # reader first).
                    self._expired = True
            self._cond.notify()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _run(self) -> None:
        close = False
        with self._cond:
            while not self._stop and not self._settled:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    self._expired = True
                    close = True
                    break
                self._cond.wait(remaining)
            close = close and not self._settled
        if close:
            close_llm_client(self._client)


def dump_failed_stream(
    dump_dir: str | None,
    reason: str,
    lines: Iterable[str],
    *,
    sentinels: Iterable[str] = (),
) -> None:
    """Write the redacted tail of a failed SSE body under ``dump_dir``.

    Best effort and bounded: at most ``_SSE_DUMP_MAX_BYTES`` per file and
    ``_SSE_DUMP_MAX_FILES`` files per directory. Never raises.
    """
    if not dump_dir:
        return
    import time
    from pathlib import Path

    try:
        root = Path(dump_dir) / _SSE_DUMP_SUBDIR
        root.mkdir(parents=True, exist_ok=True)
        if sum(1 for _ in root.glob("*.sse.txt")) >= _SSE_DUMP_MAX_FILES:
            return
        text = "\n".join(str(line) for line in lines)
        text = _redact(text, limit=1 << 30, sentinels=sentinels) if text else ""
        encoded = text.encode("utf-8", "replace")
        if len(encoded) > _SSE_DUMP_MAX_BYTES:
            encoded = encoded[-_SSE_DUMP_MAX_BYTES:]
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in reason)[:64]
        stamp = f"{time.time():.6f}".replace(".", "_")
        path = root / f"{stamp}-{safe}.sse.txt"
        path.write_bytes(encoded + b"\n")
    except (OSError, ValueError, TypeError):
        return


def _no_choices_chat_stream() -> NoReturn:
    """A chat SSE body reached ``[DONE]`` without a single choice frame."""
    raise TransportStall("chat_http_stream_no_choices", kind="upstream_stream_error")


def _content_idle_timeout() -> NoReturn:
    """The chat SSE body produced no useful token within ``timeout``."""
    raise TransportStall("chat_http_content_idle", kind="timeout")


def _reraise_transport(exc: BaseException) -> NoReturn:
    """Turn an httpx read/connect failure into ``TransportStall``. Other errors pass through."""
    import httpx

    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        raise TransportStall(f"{type(exc).__name__}:{exc}", kind="transport") from exc
    raise exc


def _bad_payload(message: str, exc: BaseException | None = None) -> NoReturn:
    error = ProtocolError(message, kind="bad_json")
    if exc is None:
        raise error
    raise error from exc


def http_timeout_seconds(timeout: float | None) -> float:
    """Positive HTTP clock. Omitted uses the ``timeout`` row. Zero is rejected.

    This path does not import httpx.
    """
    from ageval.runtime.clocks import ClockError, clock_seconds

    try:
        return clock_seconds("timeout", timeout)
    except ClockError as exc:
        raise ValueError(f"miniswe_timeout_invalid:{timeout!r}") from exc


def client_timeout(timeout: float | None) -> tuple[Any, float]:
    """httpx timeout and the numeric value passed alongside it."""
    import httpx

    value = http_timeout_seconds(timeout)
    return httpx.Timeout(value, connect=min(30.0, value)), value


def make_ephemeral_openai_client(
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
) -> Any:
    """OpenAI client whose httpx pool never keeps idle connections.

    Pass this as ``client=`` to ``litellm.completion`` so LiteLLM skips its
    in-memory client cache for that call. Only safe for OpenAI-compatible
    chat providers — never pass into ``litellm.responses`` or Anthropic paths.
    """
    import httpx
    from openai import OpenAI

    http_timeout, timeout_s = client_timeout(timeout)
    http = httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=20),
        timeout=http_timeout,
        follow_redirects=True,
        headers={"Connection": "close"},
    )
    return OpenAI(
        api_key=api_key,
        base_url=api_base,
        http_client=http,
        timeout=timeout_s,
        max_retries=0,
        default_headers={"Connection": "close"},
    )


def uses_openai_http_client(model_name: str | None) -> bool:
    """True when ``client=`` OpenAI injection is safe for ``litellm.completion``.

    Anthropic / Bedrock / etc. must not receive an OpenAI SDK client — it
    mis-routes. OpenAI-compatible gateway models use an ``openai/`` prefix
    (possibly doubled: ``openai/openai/gpt-6-sol``).

    Call this on the *remapped* chat model from
    ``chat_model_for_openai_compat_gateway`` when ``api=chat``.
    """
    name = (model_name or "").strip().lower()
    if not name:
        return False
    if name.startswith("anthropic/") or name.startswith("bedrock/"):
        return False
    if name.startswith("openai/") or name.startswith("azure/"):
        return True
    # Bare gateway ids served via OpenAI-compatible /v1/chat/completions.
    return "/" not in name


def chat_model_for_openai_compat_gateway(model_name: str | None) -> str:
    """Force LiteLLM onto OpenAI-compat chat for gateway profile model ids.

    This plugin always points ``api_base`` at an OpenAI-compatible ``…/v1``
    gateway. Profile ids such as ``anthropic/claude-opus-5-5`` are the *wire*
    ``model`` string that gateway expects (curl to ``/v1/chat/completions``
    succeeds). LiteLLM, however, treats the ``anthropic/`` prefix as “use the
    Anthropic Messages SDK”, posts to ``{api_base}/messages`` (404) or crashes
    on ``reasoning_effort=none`` (``thinking is None`` AttributeError). The
    stall wrapper then retries forever → miniswe never reaches turn1.

    Remap to ``openai/<original>`` so LiteLLM uses the OpenAI chat provider,
    the wire model stays ``anthropic/…`` (or bare ``claude-…``), and
    ``uses_openai_http_client`` enables the ephemeral ``Connection: close``
    client. Already-``openai/`` / ``azure/`` ids are unchanged (DeepSeek,
    gpt-6-sol). Responses API does not use this helper.
    """
    text = (model_name or "").strip()
    if not text:
        return text
    lower = text.lower()
    if lower.startswith(("openai/", "azure/")):
        return text
    if lower.startswith(("anthropic/", "bedrock/")):
        return f"openai/{text}"
    # LiteLLM auto-routes bare Claude ids to the Anthropic provider.
    if "/" not in text and lower.startswith("claude"):
        return f"openai/{text}"
    return text


def wire_model_name(model_name: str) -> str:
    """Strip one LiteLLM provider prefix for the gateway wire ``model`` field.

    Profile ``openai/openai/gpt-6-sol`` → wire ``openai/gpt-6-sol`` (matches
    ``curl_responses_tools_ok.sh``). ``openai/DeepSeek-V4.1-Flash`` →
    ``DeepSeek-V4.1-Flash``.
    """
    text = (model_name or "").strip()
    if "/" not in text:
        return text
    _provider, rest = text.split("/", 1)
    return rest if rest else text


def responses_url(api_base: str | None) -> str:
    """``{api_base}/responses`` with a single slash join."""
    base = (api_base or "").rstrip("/")
    if not base:
        raise ValueError("responses_url requires api_base")
    return f"{base}/responses"


def chat_completions_url(api_base: str | None) -> str:
    """``{api_base}/chat/completions`` with a single slash join."""
    base = (api_base or "").rstrip("/")
    if not base:
        raise ValueError("chat_completions_url requires api_base")
    return f"{base}/chat/completions"


class DirectResponsesResult:
    """Minimal Responses object for ``LitellmResponseModel.query`` parsers."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        self.output = data.get("output") if isinstance(data.get("output"), list) else []
        for key, value in data.items():
            if key == "output":
                continue
            setattr(self, key, value)

    def model_dump(self, mode: str = "python", **_kwargs: Any) -> dict[str, Any]:
        del mode
        return dict(self._data)

    def model_dump_json(self, **_kwargs: Any) -> str:
        return json.dumps(self._data)


def sanitize_responses_input(input_items: Any) -> Any:
    """Strip fields that make this LiteLLM gateway hang on turn2+.

    Replaying Responses ``output`` items as ``input`` with their original ``id``
    values causes a silent upstream hang (0 bytes; curl reproduces). Drop ``id``
    on reasoning/message/function_call items, drop null ``namespace``, and drop
    non-essential ``phase`` / ``status``. Keep ``call_id`` (required to pair
    function_call_output).
    """
    if isinstance(input_items, str):
        return input_items
    if not isinstance(input_items, list):
        return input_items
    drop_keys = frozenset({"id", "phase", "status"})
    out: list[Any] = []
    for item in input_items:
        if not isinstance(item, dict):
            out.append(item)
            continue
        cleaned = {
            key: value for key, value in item.items() if key not in drop_keys and value is not None
        }
        out.append(cleaned)
    return out


def post_responses_api(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    input: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
) -> DirectResponsesResult:
    """POST ``/v1/responses`` with an ephemeral no-keepalive httpx client.

    Wire shape matches ``curl_responses_tools_ok.sh``: ``model``, ``input``,
    ``tools`` (flat Responses function schema). No ``stream``, no LiteLLM
    client cache, ``Connection: close``.
    """
    url = responses_url(api_base)
    wire_model = wire_model_name(model)
    payload: dict[str, Any] = {
        "model": wire_model,
        "input": sanitize_responses_input(input),
    }
    if tools is not None:
        payload["tools"] = tools
    if extra_body:
        for key, value in extra_body.items():
            if key in {"model", "input", "tools", "api_key", "api_base", "timeout", "drop_params"}:
                continue
            payload[key] = value

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Connection": "close",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        for key, value in extra_headers.items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key] = value
        headers.setdefault("Connection", "close")

    # Optional wire dump for debugging suite-vs-curl hangs.
    dump_dir = __import__("os").environ.get("AGEVAL_MINISWE_DUMP_RESPONSES")
    if dump_dir:
        import time as _time
        from pathlib import Path as _P

        root = _P(dump_dir)
        root.mkdir(parents=True, exist_ok=True)
        stamp = f"{_time.time():.3f}"
        dump_path = root / f"req_{stamp}.json"
        dump_path.write_text(
            json.dumps(
                {
                    "url": url,
                    "headers": {
                        k: ("***" if k.lower() == "authorization" else v)
                        for k, v in headers.items()
                    },
                    "body": payload,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    import httpx

    http_timeout, _timeout_s = client_timeout(timeout)
    client = httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=10),
        timeout=http_timeout,
        follow_redirects=True,
        headers={"Connection": "close"},
    )
    register_in_flight_client(client)
    try:
        response = client.post(url, headers=headers, content=json.dumps(payload).encode("utf-8"))
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            body = (exc.response.text if exc.response is not None else "")[:800]
            status = exc.response.status_code if exc.response is not None else None
            raise_for_http_status("responses_http", status, body, cause=exc)
        try:
            data = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            _bad_payload(f"responses_http_bad_json:{response.text[:400]}", exc)
        if not isinstance(data, dict):
            _bad_payload(f"responses_http_not_object:{type(data).__name__}")
        return DirectResponsesResult(data)
    except Exception as exc:  # noqa: BLE001 — _reraise_transport always raises
        _reraise_transport(exc)
    finally:
        unregister_in_flight_client(client)
        close_llm_client(client)


def messages_url(api_base: str | None) -> str:
    """``{api_base}/messages`` with a single slash join (api_base keeps ``/v1``)."""
    base = (api_base or "").rstrip("/")
    if not base:
        raise ValueError("messages_url requires api_base")
    return f"{base}/messages"


def _anthropic_text_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    blocks: list[dict[str, Any]] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                blocks.append({"type": "text", "text": part})
            elif isinstance(part, dict) and part.get("type") in (None, "text"):
                text = part.get("text")
                if isinstance(text, str):
                    blocks.append({"type": "text", "text": text})
    return blocks or [{"type": "text", "text": ""}]


def _anthropic_tools(tools: Any) -> list[dict[str, Any]] | None:
    """OpenAI chat function tools -> Anthropic ``tools`` items."""
    if not isinstance(tools, list) or not tools:
        return None
    out: list[dict[str, Any]] = []
    for item in tools:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if item.get("type") in (None, "function") else None
        if not isinstance(fn, dict):
            fn = item
        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue
        out.append(
            {
                "name": name,
                "description": str(fn.get("description") or ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return out or None


def convert_chat_messages_to_anthropic(
    messages: Any,
    *,
    use_cache: bool = True,
) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Split OpenAI-style chat messages into (system blocks, Anthropic messages).

    Consecutive same-role turns are merged. Role ``tool`` messages become a
    user turn carrying ``tool_result`` blocks. With ``use_cache`` the last block
    of the final message (and the system block) gets a ``cache_control``
    breakpoint; gateways that reject cache_control pass ``use_cache=False``.
    """
    system_parts: list[str] = []
    turns: list[dict[str, Any]] = []
    for raw in messages or []:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "")
        if role == "system":
            system_parts.extend(b["text"] for b in _anthropic_text_blocks(raw.get("content")))
            continue
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": str(raw.get("tool_call_id") or ""),
                "content": str(raw.get("content") or ""),
            }
            if turns and turns[-1]["role"] == "user":
                turns[-1]["content"].append(block)
            else:
                turns.append({"role": "user", "content": [block]})
            continue
        if role not in ("user", "assistant"):
            continue
        blocks = _anthropic_text_blocks(raw.get("content"))
        if role == "assistant":
            for call in raw.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn_raw = call.get("function")
                fn: dict[str, Any] = fn_raw if isinstance(fn_raw, dict) else {}
                args = fn.get("arguments")
                try:
                    parsed = json.loads(args) if isinstance(args, str) and args else {}
                except json.JSONDecodeError:
                    parsed = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or f"toolu_{len(blocks)}"),
                        "name": str(fn.get("name") or ""),
                        "input": parsed if isinstance(parsed, dict) else {},
                    }
                )
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    if turns and use_cache:
        last = turns[-1]["content"][-1]
        last["cache_control"] = {"type": "ephemeral"}
    system: str | list[dict[str, Any]] | None = None
    if any(system_parts):
        joined = "\n".join(system_parts)
        if use_cache:
            system = [{"type": "text", "text": joined, "cache_control": {"type": "ephemeral"}}]
        else:
            system = joined
    return system, turns


def _anthropic_response_to_chat_completion(data: Mapping[str, Any], model: str) -> Any:
    from openai.types.chat import ChatCompletion

    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(block.get("name") or ""),
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    },
                }
            )
    stop = str(data.get("stop_reason") or "")
    finish_reason = {"tool_use": "tool_calls", "max_tokens": "length", "end_turn": "stop"}.get(
        stop, "stop"
    )
    usage_raw = data.get("usage")
    usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
    input_tokens = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return ChatCompletion.model_validate(
        {
            "id": data.get("id") or "messages",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(data.get("model") or model),
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": input_tokens + cache_read + cache_creation,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + cache_read + cache_creation + output_tokens,
                "prompt_tokens_details": {
                    "cached_tokens": cache_read,
                    "cache_creation_input_tokens": cache_creation,
                },
            },
        }
    )


def _assemble_messages_stream(lines: Any) -> dict[str, Any]:
    """Fold Anthropic Messages SSE events into one non-stream-shaped message dict."""
    message: dict[str, Any] = {"content": [], "usage": {}}
    blocks: dict[int, dict[str, Any]] = {}
    tool_json: dict[int, list[str]] = {}
    stop_reason: str | None = None
    for raw_line in lines:
        line = raw_line.strip() if isinstance(raw_line, str) else ""
        if not line or line.startswith(":") or line.startswith("event:"):
            continue
        if not line.startswith("data:"):
            continue
        body = line[len("data:") :].strip()
        if not body or body == "[DONE]":
            continue
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "message_start":
            msg = obj.get("message")
            if isinstance(msg, dict):
                for key in ("id", "model", "role"):
                    if msg.get(key) is not None:
                        message[key] = msg[key]
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    message["usage"].update(usage)
        elif kind == "content_block_start":
            index = int(obj.get("index") or 0)
            block = obj.get("content_block")
            if not isinstance(block, dict):
                block = {}
            wire_type = str(block.get("type") or "text")
            if wire_type == "text":
                blocks[index] = {"type": "text", "text": str(block.get("text") or "")}
            elif wire_type == "tool_use":
                blocks[index] = {
                    "type": "tool_use",
                    "id": str(block.get("id") or ""),
                    "name": str(block.get("name") or ""),
                }
            # thinking / redacted_thinking blocks are not part of the chat result.
        elif kind == "content_block_delta":
            index = int(obj.get("index") or 0)
            current = blocks.get(index)
            if not isinstance(current, dict):
                current = {"type": "text", "text": ""}
                blocks[index] = current
            delta = obj.get("delta")
            if not isinstance(delta, dict):
                continue
            delta_type = delta.get("type")
            if delta_type == "text_delta" and isinstance(delta.get("text"), str):
                current["text"] = str(current.get("text") or "") + delta["text"]
            elif delta_type == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                tool_json.setdefault(index, []).append(delta["partial_json"])
        elif kind == "content_block_stop":
            index = int(obj.get("index") or 0)
            current = blocks.get(index)
            if isinstance(current, dict) and current.get("type") == "tool_use":
                raw = "".join(tool_json.get(index) or [])
                try:
                    parsed = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    parsed = {}
                current["input"] = parsed if isinstance(parsed, dict) else {}
        elif kind == "message_delta":
            delta = obj.get("delta")
            if isinstance(delta, dict) and delta.get("stop_reason"):
                stop_reason = str(delta["stop_reason"])
            usage = obj.get("usage")
            if isinstance(usage, dict):
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                ):
                    if usage.get(key) is not None:
                        message["usage"][key] = usage[key]
        elif kind == "error":
            error = obj.get("error")
            error = error if isinstance(error, dict) else {}
            error_type = str(error.get("type") or "")
            message = f"messages_stream_error:{json.dumps(error)[:400]}"
            if error_type in {"overloaded_error", "api_error", "rate_limit_error"}:
                raise TransportStall(message, kind="http")
            _bad_payload(message)
    if not blocks:
        # An upstream that closes the stream without text or tool_use is a
        # transport stall, not a request the caller can fix; retry it.
        raise TransportStall("messages_stream_empty", kind="transport")
    for index, current in blocks.items():
        if current.get("type") == "tool_use" and "input" not in current:
            raw = "".join(tool_json.get(index) or [])
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                parsed = {}
            current["input"] = parsed if isinstance(parsed, dict) else {}
    message["content"] = [blocks[i] for i in sorted(blocks)]
    message["stop_reason"] = stop_reason or "end_turn"
    return message


def post_messages_api(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
    stream: bool = False,
    prompt_cache: bool = True,
) -> Any:
    """POST ``{api_base}/messages`` (Anthropic native) and return a ChatCompletion.

    Native Messages is the only 1Key path that applies prompt caching
    (``cache_read_input_tokens``); the OpenAI-compat ``/chat/completions``
    shape drops ``cache_control``. With ``stream`` the client consumes SSE and
    folds it back into the same ChatCompletion, so ``timeout`` bounds the gap
    between events instead of the whole turn.
    """
    url = messages_url(api_base)
    wire_model = wire_model_name(model)
    body_opts = dict(extra_body or {})
    effort = body_opts.pop("reasoning_effort", None)
    body_opts.pop("timeout", None)
    system, turns = convert_chat_messages_to_anthropic(messages, use_cache=prompt_cache)
    payload: dict[str, Any] = {"model": wire_model, "messages": turns}
    if system:
        payload["system"] = system
    wire_tools = _anthropic_tools(tools)
    if wire_tools:
        payload["tools"] = wire_tools
    max_tokens = body_opts.get("max_tokens")
    if not isinstance(max_tokens, int) or max_tokens <= 0:
        max_tokens = 8192
    payload["max_tokens"] = max_tokens
    if isinstance(effort, str):
        tier = effort.strip().lower()
        if tier and tier != "none":
            # claude-opus-5-5 rejects thinking.budget_tokens; it uses adaptive
            # thinking with the effort carried on output_config.
            payload["thinking"] = {"type": "adaptive"}
            payload["output_config"] = {"effort": tier}
    allowed_passthrough = {"temperature", "top_p", "top_k", "stop_sequences", "metadata"}
    for key, value in body_opts.items():
        if key in allowed_passthrough or key.startswith("anthropic_"):
            payload[key] = value
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Connection": "close",
        "anthropic-version": "2023-06-01",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        for key, value in extra_headers.items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key] = value
    if stream:
        payload["stream"] = True

    import httpx

    http_timeout, _timeout_s = client_timeout(timeout)
    client = httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=10),
        timeout=http_timeout,
        follow_redirects=True,
        headers={"Connection": "close"},
    )
    register_in_flight_client(client)
    try:
        body = json.dumps(payload).encode("utf-8")
        if stream:
            with client.stream("POST", url, headers=headers, content=body) as response:
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    try:
                        text = exc.response.read().decode("utf-8", "replace")
                    except httpx.HTTPError:
                        text = ""
                    status = exc.response.status_code if exc.response is not None else None
                    raise_for_http_status("messages_http", status, text[:800], cause=exc)
                data = _assemble_messages_stream(response.iter_lines())
            return _anthropic_response_to_chat_completion(data, wire_model)
        response = client.post(url, headers=headers, content=body)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            body_text = (exc.response.text if exc.response is not None else "")[:800]
            status = exc.response.status_code if exc.response is not None else None
            raise_for_http_status("messages_http", status, body_text, cause=exc)
        try:
            data = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            _bad_payload(f"messages_http_bad_json:{response.text[:400]}", exc)
        if not isinstance(data, dict):
            _bad_payload(f"messages_http_not_object:{type(data).__name__}")
        return _anthropic_response_to_chat_completion(data, wire_model)
    except Exception as exc:  # noqa: BLE001 — _reraise_transport always raises
        _reraise_transport(exc)
    finally:
        unregister_in_flight_client(client)
        close_llm_client(client)


def bind_direct_messages_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    stream: bool | None = None,
    prompt_cache: bool = True,
) -> None:
    """Replace ``LitellmModel._query`` with a native Anthropic Messages POST."""
    if not hasattr(model, "_query"):
        return
    model._ageval_wire = "chat"  # type: ignore[attr-defined]
    try:
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL
    except ImportError:  # pragma: no cover
        return
    model_name = getattr(getattr(model, "config", None), "model_name", None) or ""
    model_kwargs = dict(getattr(getattr(model, "config", None), "model_kwargs", None) or {})

    def _query(messages: Any, **kwargs: Any) -> Any:
        del kwargs
        recycle_llm_clients()
        extra_headers = model_kwargs.get("extra_headers")
        headers = dict(extra_headers) if isinstance(extra_headers, dict) else None
        reserved = {
            "api_key",
            "api_base",
            "drop_params",
            "timeout",
            "request_timeout",
            "extra_headers",
            "client",
        }
        extra_body = {k: v for k, v in model_kwargs.items() if k not in reserved}
        try:
            return post_messages_api(
                api_base=api_base or model_kwargs.get("api_base"),
                api_key=api_key or model_kwargs.get("api_key"),
                model=str(model_name),
                messages=messages,
                tools=[BASH_TOOL],
                timeout=timeout,
                extra_headers=headers,
                extra_body=extra_body or None,
                stream=bool(stream),
                prompt_cache=prompt_cache,
            )
        finally:
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]


def _chat_stream_enabled(explicit: bool | None) -> bool:
    """Default chat streaming on; env ``AGEVAL_MINISWE_CHAT_STREAM=0`` disables.

    Explicit ``stream=`` on ``post_chat_completions`` wins over the env.
    """
    if explicit is not None:
        return bool(explicit)
    import os

    raw = (os.environ.get("AGEVAL_MINISWE_CHAT_STREAM") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _merge_thinking_blocks(dst: list[dict[str, Any]], src: Any) -> None:
    """Append streamed ``thinking`` text into blocks by index."""
    if not isinstance(src, list):
        return
    for i, block in enumerate(src):
        if not isinstance(block, dict):
            continue
        while len(dst) <= i:
            dst.append({"type": "thinking", "thinking": ""})
        cur = dst[i]
        if not isinstance(cur, dict):
            cur = {"type": "thinking", "thinking": ""}
            dst[i] = cur
        if block.get("type"):
            cur["type"] = block["type"]
        piece = block.get("thinking")
        if isinstance(piece, str) and piece:
            cur["thinking"] = str(cur.get("thinking") or "") + piece
        # Preserve other non-empty fields from the first sighting.
        for key, value in block.items():
            if key in {"type", "thinking"}:
                continue
            if key not in cur and value is not None:
                cur[key] = value


def _merge_tool_call_delta(tool_calls: dict[int, dict[str, Any]], deltas: Any) -> None:
    """Accumulate OpenAI-style streamed ``tool_calls`` deltas by ``index``."""
    if not isinstance(deltas, list):
        return
    for delta in deltas:
        if not isinstance(delta, dict):
            continue
        try:
            index = int(delta.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        slot = tool_calls.setdefault(
            index,
            {
                "id": None,
                "type": "function",
                "function": {"name": "", "arguments": ""},
            },
        )
        if delta.get("id"):
            slot["id"] = delta["id"]
        if delta.get("type"):
            slot["type"] = delta["type"]
        if "caller" in delta and delta["caller"] is not None and "caller" not in slot:
            slot["caller"] = delta["caller"]
        fn = delta.get("function")
        if isinstance(fn, dict):
            target = slot.setdefault("function", {"name": "", "arguments": ""})
            if fn.get("name"):
                target["name"] = str(target.get("name") or "") + str(fn["name"])
            args = fn.get("arguments")
            if isinstance(args, str) and args:
                target["arguments"] = str(target.get("arguments") or "") + args


def assemble_chat_completion_from_stream(
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Fold SSE ``chat.completion.chunk`` objects into one chat.completion dict.

    Preserves ``tool_calls``, ``reasoning_content``, ``thinking_blocks``, and
    ``provider_specific_fields`` the non-stream path already kept via
    ``ChatCompletion.model_validate``.
    """
    if not chunks:
        raise RuntimeError("chat_http_stream_empty")

    meta: dict[str, Any] = {}
    role = "assistant"
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    thinking_blocks: list[dict[str, Any]] = []
    provider_thinking: list[dict[str, Any]] = []
    provider_extra: dict[str, Any] = {}
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None

    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        for key in ("id", "created", "model", "system_fingerprint", "service_tier"):
            if key in chunk and chunk[key] is not None and key not in meta:
                meta[key] = chunk[key]
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            fr = choice.get("finish_reason")
            if fr:
                finish_reason = fr
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                continue
            if delta.get("role"):
                role = str(delta["role"])
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
            rpiece = delta.get("reasoning_content")
            if isinstance(rpiece, str) and rpiece:
                reasoning_parts.append(rpiece)
            if "thinking_blocks" in delta:
                _merge_thinking_blocks(thinking_blocks, delta.get("thinking_blocks"))
            _merge_tool_call_delta(tool_calls, delta.get("tool_calls"))
            psf = delta.get("provider_specific_fields")
            if isinstance(psf, dict):
                if "thinking_blocks" in psf:
                    _merge_thinking_blocks(provider_thinking, psf.get("thinking_blocks"))
                for key, value in psf.items():
                    if key == "thinking_blocks":
                        continue
                    if key not in provider_extra and value is not None:
                        provider_extra[key] = value

    message: dict[str, Any] = {
        "role": role,
        "content": "".join(content_parts) if content_parts else "",
    }
    saw_reasoning = False
    for c in chunks:
        if not isinstance(c, dict):
            continue
        for ch in c.get("choices") or []:
            if (
                isinstance(ch, dict)
                and isinstance(ch.get("delta"), dict)
                and "reasoning_content" in ch["delta"]
            ):
                saw_reasoning = True
                break
        if saw_reasoning:
            break
    if reasoning_parts or saw_reasoning:
        message["reasoning_content"] = "".join(reasoning_parts)
    if thinking_blocks:
        message["thinking_blocks"] = thinking_blocks
    if provider_thinking or provider_extra:
        psf_out = dict(provider_extra)
        if provider_thinking:
            psf_out["thinking_blocks"] = provider_thinking
        message["provider_specific_fields"] = psf_out
    if tool_calls:
        ordered = [tool_calls[i] for i in sorted(tool_calls)]
        # Normalize required OpenAI fields.
        cleaned: list[dict[str, Any]] = []
        for tc in ordered:
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            item: dict[str, Any] = {
                "id": tc.get("id") or "",
                "type": tc.get("type") or "function",
                "function": {
                    "name": str(fn.get("name") or ""),
                    "arguments": str(fn.get("arguments") or ""),
                },
            }
            if "caller" in tc:
                item["caller"] = tc["caller"]
            cleaned.append(item)
        message["tool_calls"] = cleaned

    data: dict[str, Any] = {
        "id": meta.get("id") or "chatcmpl-stream",
        "created": meta.get("created") or 0,
        "model": meta.get("model") or "",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop"),
                "message": message,
            }
        ],
    }
    for key in ("system_fingerprint", "service_tier"):
        if key in meta:
            data[key] = meta[key]
    if usage is not None:
        data["usage"] = usage
    return data


def post_chat_completions(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
    stream: bool | None = None,
    sse_dump_dir: str | None = None,
) -> Any:
    """POST ``/v1/chat/completions`` with an ephemeral no-keepalive httpx client.

    Bypasses ``litellm.completion`` / OpenAI SDK entirely so a sticky gateway
    hang cannot ignore ``timeout=`` or leave the Future watchdog unable to
    abandon (see attempt_1c23ff53). Returns an OpenAI ``ChatCompletion`` so
    ``LitellmModel.query`` parsers keep working.

    Chat Completions default to **SSE streaming** (``stream=True``): first
    tokens arrive in seconds even when non-stream TTFB is minutes under
    ``reasoning_effort=max``. Chunks are assembled into one final assistant
    message including ``tool_calls`` and reasoning fields the non-stream path
    already preserved. ``timeout`` is the httpx per-read socket bound (and
    connect) and, once response headers have arrived, the content-idle budget.
    Only a non-empty content, reasoning, or tool-call fragment resets that
    budget. Comments, blank lines, empty deltas, and usage-only frames do not.
    When the budget expires the client closes the socket and raises
    ``TransportStall`` ``chat_http_content_idle``. Set ``stream=False`` or
    ``AGEVAL_MINISWE_CHAT_STREAM=0`` to force the legacy non-stream POST.
    Responses API is untouched (``post_responses_api`` stays non-stream).

    An in-stream upstream error (``data: {"error": ...}``, ``event: error``)
    or a ``[DONE]`` stream that never carried a choice raises
    ``TransportStall`` (or ``ModelConfigError`` for a non-retryable 4xx
    code), never an empty assistant message. On those failures, on content
    idle, and on an incomplete stream, the redacted tail of the raw SSE is
    written under ``sse_dump_dir`` when given.
    """
    from collections import deque

    import httpx
    from openai.types.chat import ChatCompletion

    url = chat_completions_url(api_base)
    wire_model = wire_model_name(model)
    use_stream = _chat_stream_enabled(stream)
    # Allow extra_body to force stream on/off only when caller left stream=None
    # and did not set the env-driven default path via explicit False/True.
    if stream is None and isinstance(extra_body, dict) and "stream" in extra_body:
        use_stream = bool(extra_body.get("stream"))

    payload: dict[str, Any] = {
        "model": wire_model,
        "messages": chat_messages_for_wire(messages),
    }
    if tools is not None:
        payload["tools"] = tools
    if extra_body:
        for key, value in extra_body.items():
            if key in {
                "model",
                "messages",
                "tools",
                "api_key",
                "api_base",
                "timeout",
                "drop_params",
                "client",
                "stream",  # owned by this function / flag
            }:
                continue
            payload[key] = value

    if use_stream:
        payload["stream"] = True
        # Ask the gateway for a final usage object on the stream (OpenAI shape).
        so = payload.get("stream_options")
        if not isinstance(so, dict):
            payload["stream_options"] = {"include_usage": True}
        else:
            so = dict(so)
            so.setdefault("include_usage", True)
            payload["stream_options"] = so

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Connection": "close",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        for key, value in extra_headers.items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key] = value
        headers.setdefault("Connection", "close")

    # read= timeout → per-read socket bound (full-body wait when non-stream).
    # Chat SSE also uses it as the content-idle budget. connect stays capped
    # so DNS/TCP failures fail fast.
    http_timeout, _timeout_s = client_timeout(timeout)
    secrets = tuple(s for s in (api_key,) if s)
    client = httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=10),
        timeout=http_timeout,
        follow_redirects=True,
        headers={"Connection": "close"},
    )
    register_in_flight_client(client)
    stream_idle: _ContentIdleWatch | None = None
    stream_tail: deque[str] = deque()
    try:
        body_bytes = json.dumps(payload).encode("utf-8")
        if not use_stream:
            response = client.post(url, headers=headers, content=body_bytes)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                body = (exc.response.text if exc.response is not None else "")[:800]
                status = exc.response.status_code if exc.response is not None else None
                raise_for_http_status("chat_http", status, body, cause=exc)
            try:
                data = response.json()
            except (json.JSONDecodeError, ValueError) as exc:
                _bad_payload(f"chat_http_bad_json:{response.text[:400]}", exc)
            if not isinstance(data, dict):
                _bad_payload(f"chat_http_not_object:{type(data).__name__}")
            if data.get("error") and not data.get("choices"):
                raise_stream_error("chat_http_body_error", data, sentinels=secrets)
            return ChatCompletion.model_validate(data)

        t0 = time.perf_counter()
        ttfb: float | None = None
        chunks: list[dict[str, Any]] = []
        saw_done = False
        saw_choices = False
        event: str | None = None
        stream_tail = deque(maxlen=_SSE_TAIL_LINES)
        stream_idle = _ContentIdleWatch(client, _timeout_s)
        with client.stream("POST", url, headers=headers, content=body_bytes) as response:
            try:
                if response.status_code >= 400:
                    err_body = (response.read() or b"").decode("utf-8", "replace")[:800]
                    raise_for_http_status("chat_http", response.status_code, err_body)
                # Header wait used the socket read timeout. Content idle starts now.
                stream_idle.start()
                for line in response.iter_lines():
                    if not stream_idle.observe_open():
                        _content_idle_timeout()
                    if not line:
                        # Blank line ends one SSE event; the event name does not carry over.
                        event = None
                        continue
                    stream_tail.append(line)
                    if ttfb is None:
                        ttfb = time.perf_counter() - t0
                        # Suite logs read stderr. stdout is the run result document.
                        print(
                            f"miniswe_chat_stream_ttfb:{ttfb:.3f}",
                            file=sys.stderr,
                            flush=True,
                        )
                    if line.startswith("event:"):
                        event = line[6:].strip() or None
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_s = line[5:].strip()
                    if not data_s:
                        continue
                    if data_s == "[DONE]":
                        saw_done = True
                        break
                    try:
                        obj = json.loads(data_s)
                    except json.JSONDecodeError as exc:
                        _bad_payload(f"chat_http_bad_json:{data_s[:400]}", exc)
                    if not isinstance(obj, dict):
                        _bad_payload(f"chat_http_stream_not_object:{type(obj).__name__}")
                    if is_stream_error_chunk(obj, event):
                        # Even after partial tool_calls: a turn that ended in an
                        # upstream error is not a completed turn (openai-python
                        # raises here too). Do not assemble what came before.
                        dump_failed_stream(
                            sse_dump_dir, "stream_error", stream_tail, sentinels=secrets
                        )
                        raise_stream_error("chat_http_stream_error", obj, sentinels=secrets)
                    saw_choices = saw_choices or _chunk_has_choices(obj)
                    if _chunk_resets_content_idle(obj):
                        stream_idle.touch()
                    chunks.append(obj)
            finally:
                # Latch the timer before ``response.close()``. A slow close
                # must not turn a body that already finished inside the
                # budget into content idle.
                stream_idle.stop()
        if stream_idle.fired():
            _content_idle_timeout()

        if not chunks:
            _bad_payload("chat_http_stream_empty")
        # EOF without the SSE terminator is a cut socket (macOS often reports
        # that as a clean end, Linux as EBADF). It is not a finished completion.
        if not saw_done:
            dump_failed_stream(sse_dump_dir, "stream_incomplete", stream_tail, sentinels=secrets)
            _incomplete_chat_stream()
        # Usage-only (``choices: []``) or other choice-less frames + [DONE]:
        # the gateway produced no model turn. Assembling would yield an empty
        # assistant that the harness misreads as "no tool call" (FormatError).
        if not saw_choices:
            dump_failed_stream(sse_dump_dir, "stream_no_choices", stream_tail, sentinels=secrets)
            _no_choices_chat_stream()
        data = assemble_chat_completion_from_stream(chunks)
        return ChatCompletion.model_validate(data)
    except Exception as exc:  # noqa: BLE001 — _reraise_transport always raises
        if stream_idle is not None and stream_idle.fired():
            dump_failed_stream(sse_dump_dir, "content_idle", stream_tail, sentinels=secrets)
            if isinstance(exc, TransportStall) and exc.message == "chat_http_content_idle":
                raise
            raise TransportStall("chat_http_content_idle", kind="timeout") from exc
        _reraise_transport(exc)
    finally:
        unregister_in_flight_client(client)
        close_llm_client(client)


def bind_direct_completion_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    stream: bool | None = None,
    sse_dump_dir: str | None = None,
) -> None:
    """Replace ``LitellmModel._query`` with curl-equivalent httpx chat POST.

    Same rationale as ``bind_direct_responses_client``: no LiteLLM client cache,
    no OpenAI SDK ``client=`` injection, hard httpx timeout, in-flight socket
    tracked for ``kill_in_flight`` / ``SHUT_RDWR``.
    """
    if not hasattr(model, "_query"):
        return
    # Set before the tool import. A failed import still leaves a chat model,
    # and the resume wrapper uses this to decide whether to attach tool_calls.
    model._ageval_wire = "chat"  # type: ignore[attr-defined]
    try:
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL
    except ImportError:  # pragma: no cover
        return

    model_name = getattr(getattr(model, "config", None), "model_name", None) or ""
    model_kwargs = dict(getattr(getattr(model, "config", None), "model_kwargs", None) or {})

    def _query(messages: Any, **kwargs: Any) -> Any:
        del kwargs  # LitellmModel may forward client=; ignore — we own the HTTP path.
        recycle_llm_clients()
        extra_headers = model_kwargs.get("extra_headers")
        headers = dict(extra_headers) if isinstance(extra_headers, dict) else None
        reserved = {
            "api_key",
            "api_base",
            "drop_params",
            "timeout",
            "request_timeout",
            "extra_headers",
            "client",
        }
        extra_body = {k: v for k, v in model_kwargs.items() if k not in reserved}
        try:
            return post_chat_completions(
                api_base=api_base or model_kwargs.get("api_base"),
                api_key=api_key or model_kwargs.get("api_key"),
                model=str(model_name),
                messages=messages,
                tools=[BASH_TOOL],
                timeout=timeout,
                extra_headers=headers,
                extra_body=extra_body or None,
                stream=stream,
                sse_dump_dir=sse_dump_dir,
            )
        finally:
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]


def bind_ephemeral_completion_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    pass_client: bool = True,
) -> None:
    """Patch ``model._query`` so each chat completion avoids sticky keep-alive.

    ``pass_client=True``: inject ephemeral OpenAI ``client=`` (OpenAI-compatible
    chat only).

    ``pass_client=False``: only flush LiteLLM's client cache (legacy; prefer
    ``bind_direct_responses_client`` for Responses API).
    """
    if not hasattr(model, "_query"):
        return
    orig = model._query

    def _query(messages: Any, **kwargs: Any) -> Any:
        recycle_llm_clients()
        # Force a finite timeout into litellm.completion. LiteLLM's OpenAI path
        # passes ``timeout=`` through to ``chat.completions.create``; without it
        # the SDK can land on ``Timeout(None)`` / read=600 and ignore the
        # ephemeral client's httpx timeout — hang past the stall watchdog's
        # ability to free the gateway socket (watchdog abandons the Future but
        # the orphan keeps ESTAB until we kill_in_flight).
        call_kwargs = dict(kwargs)
        call_kwargs["timeout"] = http_timeout_seconds(timeout)
        if not pass_client:
            try:
                return orig(messages, **call_kwargs)
            finally:
                recycle_llm_clients()
        client = make_ephemeral_openai_client(api_key=api_key, api_base=api_base, timeout=timeout)
        register_in_flight_client(client)
        try:
            return orig(messages, client=client, **call_kwargs)
        finally:
            unregister_in_flight_client(client)
            close_llm_client(client)
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]


def bind_direct_responses_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
) -> None:
    """Replace ``LitellmResponseModel._query`` with curl-equivalent httpx POST.

    Bypasses ``litellm.responses`` entirely: no cached ``HTTPHandler`` pool,
    no OpenAI ``client=`` injection. Body matches the working direct probe
    (flat Responses tools, wire model without the LiteLLM provider prefix).
    """
    if not hasattr(model, "_query"):
        return
    # Responses input is not Chat Completions tool_calls. Mark it even when the
    # direct client cannot bind, so resume does not attach a chat tool_calls list.
    model._ageval_wire = "responses"  # type: ignore[attr-defined]
    try:
        from minisweagent.models.utils.actions_toolcall_response import (
            BASH_TOOL_RESPONSE_API,
        )
    except ImportError:  # pragma: no cover
        return

    model_name = getattr(getattr(model, "config", None), "model_name", None) or ""
    model_kwargs = dict(getattr(getattr(model, "config", None), "model_kwargs", None) or {})

    def _query(messages: Any, **kwargs: Any) -> Any:
        del kwargs  # LitellmResponseModel may forward client=; ignore.
        recycle_llm_clients()
        extra_headers = model_kwargs.get("extra_headers")
        headers = dict(extra_headers) if isinstance(extra_headers, dict) else None
        # Optional body knobs from profile extra_body (already merged into model_kwargs).
        reserved = {
            "api_key",
            "api_base",
            "drop_params",
            "timeout",
            "request_timeout",
            "extra_headers",
        }
        extra_body = {k: v for k, v in model_kwargs.items() if k not in reserved}
        try:
            return post_responses_api(
                api_base=api_base or model_kwargs.get("api_base"),
                api_key=api_key or model_kwargs.get("api_key"),
                model=str(model_name),
                input=messages,
                tools=[BASH_TOOL_RESPONSE_API],
                timeout=timeout,
                extra_headers=headers,
                extra_body=extra_body or None,
            )
        finally:
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]
