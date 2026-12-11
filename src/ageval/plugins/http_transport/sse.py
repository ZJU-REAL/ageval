"""Incremental stdlib HTTP/SSE transport shared by first-party HTTP executors.

Owns:
- incremental UTF-8 + SSE frame decoding (CRLF, comments, multi-line ``data:``);
- tracked HTTP/HTTPS connections that support connect-time & in-flight socket
  teardown via ``SHUT_RDWR``;
- one reader thread with monotonic timing, correlation headers, and deadlines
  (total ceiling, first-event, idle);
- unified non-streaming JSON POST (``exchange_json``) under the same watchdog
  and cancellation contract.
"""

from __future__ import annotations

import codecs
import contextlib
import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from ageval.evidence.redaction import redact_text
from ageval.plugins.http_transport.errors import StreamProtocolError, redact_provider_text
from ageval.plugins.http_transport.stall_watch import (
    EventHook,
    StreamConsumer,
    StreamOutcome,
    StreamSnapshot,
    utc_at,
)

MAX_BUFFER = 8 * 1024 * 1024
MAX_EVENTS = 100_000
POLL_SECONDS = 0.02
READ_SIZE = 4096
JOIN_GRACE_SECONDS = 1.0

_CORRELATION_HEADERS = {
    "x-client-request-id": "x_client_request_id",
    "x-litellm-call-id": "x_litellm_call_id",
    "x-request-id": "x_request_id",
}

_JOURNAL_KEYS = frozenset(
    {
        "stream",
        "sse_events",
        "heartbeat_events",
        "assistant_chars",
        "thought_chars",
        "tool_chars",
        "parsed_frames",
        "headers_ms",
        "first_event_ms",
        "first_output_ms",
        "last_output_ms",
        "max_idle_ms",
        "duration_ms",
        "reader_stopped",
        "stream_outcome",
        "error_origin",
    }
)


class SSEDecoder:
    """Incremental UTF-8/SSE framing with bounded buffers.

    Comments (``:`` lines), ``event:``, ``id:`` and ``retry:`` fields are
    framing, not answer progress.
    """

    def __init__(self, *, strict_eof: bool = False) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._strict_eof = strict_eof
        self._pending = ""
        self._data: list[str] = []
        self._frame_size = 0
        self.comments = 0
        self.frames = 0

    def feed(self, chunk: bytes, *, final: bool = False) -> list[str]:
        text = self._decoder.decode(chunk, final=final)
        self._pending += text
        if len(self._pending) > MAX_BUFFER:
            raise StreamProtocolError("stream_frame_too_large")
        frames: list[str] = []
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self._line(line, frames)
        if final:
            if self._strict_eof:
                if self._pending or self._data:
                    raise StreamProtocolError("stream_unterminated_frame")
            else:
                if self._pending:
                    line, self._pending = self._pending, ""
                    self._line(line, frames)
                if self._data:
                    frames.append("\n".join(self._data))
                    self._data.clear()
                    self._frame_size = 0
        return frames

    def _line(self, line: str, frames: list[str]) -> None:
        line = line.removesuffix("\r")
        if line == "":
            if self._data:
                frames.append("\n".join(self._data))
                self.frames += 1
            self._data.clear()
            self._frame_size = 0
            return
        if line.startswith(":"):
            self.comments += 1
            return
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            self._frame_size += len(value)
            if self._frame_size > MAX_BUFFER:
                raise StreamProtocolError("stream_frame_too_large")
            self._data.append(value)


def exchange_json(
    req: urllib.request.Request,
    *,
    http_timeout: float,
    total_timeout: float,
    watchdog_ceiling: bool,
    cancel: threading.Event | None = None,
    http_error_limit: int = 800,
    thread_name: str = "ageval-http-json",
) -> tuple[str, Any]:
    """POST ``req`` for a single JSON body under the HTTP clock and ceiling."""
    box: dict[str, Any] = {}

    def _post() -> None:
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as resp:
                box["raw"] = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            box["http_code"] = exc.code
            box["http_body"] = _http_error_body(exc, limit=http_error_limit)
            exc.close()
        except json.JSONDecodeError:
            box["protocol"] = "bad_json"
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            box["transport"] = type(exc).__name__

    worker = threading.Thread(target=_post, name=thread_name, daemon=True)
    worker.start()
    deadline = time.monotonic() + total_timeout
    while worker.is_alive():
        if cancel is not None and cancel.is_set():
            return "cancelled", None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        worker.join(min(0.05, remaining))
    if cancel is not None and cancel.is_set():
        return "cancelled", None
    if worker.is_alive():
        return ("watchdog" if watchdog_ceiling else "transport"), (
            None if watchdog_ceiling else "TimeoutError"
        )
    if "http_code" in box:
        return "http", box
    if "protocol" in box:
        return "protocol", box["protocol"]
    if "transport" in box:
        return "transport", box["transport"]
    return "ok", box.get("raw")


def exchange_sse(
    req: urllib.request.Request,
    *,
    consumer: StreamConsumer,
    http_timeout: float,
    total_timeout: float,
    watchdog_ceiling: bool,
    cancel: threading.Event,
    first_event_timeout: float | None,
    idle_timeout: float | None,
    on_event: EventHook | None = None,
    on_progress: Callable[[bool], None] | None = None,
    on_abort_hook: Callable[[Callable[[], None] | None], None] | None = None,
    exchange_id: str | None = None,
    strict_eof: bool = False,
    idle_starts_at_headers: bool = False,
    timeout_detail: str = "TimeoutError",
    raw_outcome_names: bool = False,
    http_error_limit: int = 800,
    redaction_sentinels: tuple[str, ...] = (),
) -> StreamOutcome:
    """POST ``req`` and consume SSE frames until terminal, deadline, or cancel."""
    start = time.monotonic()
    deadline = start + total_timeout
    abort = _Abort()
    box = _Box()
    exchange_key = exchange_id or uuid4().hex
    metrics = _Metrics(start, exchange_key, raw_outcome_names=raw_outcome_names)
    decoder = SSEDecoder(strict_eof=strict_eof)
    if not req.has_header("x-client-request-id"):
        req.add_header("x-client-request-id", exchange_key)

    if on_abort_hook is not None:
        on_abort_hook(abort.abort)

    def record(event: str, **fields: Any) -> None:
        if on_event is not None:
            on_event(event, {"exchange_started_ms": 0.0, **fields})

    def consume(frames: list[str]) -> None:
        for frame in frames:
            if abort.stop.is_set():
                return
            at = utc_at()
            counts = consumer.feed(frame, at=at)
            now = time.monotonic()
            snapshot = metrics.frame(now, counts, comments=decoder.comments, frames=decoder.frames)
            if on_progress is not None and any(v > 0 for v in counts.values()):
                on_progress(False)
            record("sse", **snapshot, done=consumer.done)
            if consumer.done:
                box.set_raw(consumer.finish())
                return

    def reader() -> None:
        try:
            opener = _tracking_opener(abort)
            open_timeout = (
                min(http_timeout, total_timeout) if idle_starts_at_headers else http_timeout
            )
            resp = opener.open(req, timeout=open_timeout)
            with resp:
                status = _status_of(resp)
                abort.attach_response(resp)
                if abort.stop.is_set():
                    return
                headers_ms = metrics.headers(
                    getattr(resp, "headers", None),
                    reset_idle=idle_starts_at_headers,
                )
                record("headers", http_status=status, headers_ms=headers_ms)
                if status != 200:
                    raw_body = _read_status_body(resp, limit=http_error_limit)
                    body = (
                        redact_text(raw_body, extra_sentinels=redaction_sentinels)
                        if redaction_sentinels
                        else raw_body
                    )
                    box.set_http(status, body)
                    return
                _require_event_stream(resp)
                while not abort.stop.is_set():
                    chunk = resp.read1(READ_SIZE)
                    if not chunk:
                        break
                    frames = decoder.feed(chunk)
                    metrics.comments(decoder.comments)
                    consume(frames)
                    if box.has_raw():
                        return
                if abort.stop.is_set():
                    return
                frames = decoder.feed(b"", final=True)
                metrics.comments(decoder.comments)
                consume(frames)
                if box.has_raw():
                    return
                box.set_raw(consumer.finish())
        except urllib.error.HTTPError as exc:
            raw_body = _http_error_body(exc, limit=http_error_limit)
            body = (
                redact_text(raw_body, extra_sentinels=redaction_sentinels)
                if redaction_sentinels
                else raw_body
            )
            metrics.headers(getattr(exc, "headers", None), reset_idle=False)
            box.set_http(exc.code, body)
            exc.close()
        except StreamProtocolError as exc:
            box.set_protocol(exc.kind)
        except UnicodeDecodeError:
            box.set_protocol("stream_utf8_invalid")
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            box.set_transport(type(exc).__name__)

    worker = threading.Thread(target=reader, name="ageval-http-sse", daemon=True)
    worker.start()
    kind: str | None = None
    detail: Any = None
    try:
        while worker.is_alive():
            now = time.monotonic()
            if cancel.is_set():
                kind, detail = "cancelled", None
                break
            if now >= deadline:
                kind = "watchdog" if watchdog_ceiling else "transport"
                detail = None if watchdog_ceiling else timeout_detail
                break
            if (
                first_event_timeout is not None
                and metrics.first_event_ms() is None
                and now - start >= first_event_timeout
            ):
                kind, detail = "transport", "stream_first_event_timeout"
                break
            if (
                idle_timeout is not None
                and (not idle_starts_at_headers or metrics.headers_received())
                and now - metrics.last_output_at() >= idle_timeout
            ):
                kind, detail = "transport", "stream_idle_timeout"
                break
            worker.join(POLL_SECONDS)
        if kind is not None:
            abort.abort()
        if worker.is_alive():
            worker.join(JOIN_GRACE_SECONDS)
        if cancel.is_set():
            kind, detail = "cancelled", None
        elif kind is None:
            kind, detail = box.outcome()
        metrics.set_outcome(kind)
        if on_progress is not None:
            on_progress(True)
        final_snapshot = consumer.snapshot()
        final_metrics = metrics.snapshot(reader_stopped=not worker.is_alive())
        final_metrics["error_origin"] = _origin_for(kind, detail, final_snapshot)
        record("finished", **_journal_fields(final_metrics))
        return StreamOutcome(
            kind=kind,
            detail=detail,
            metrics=final_metrics,
            snapshot=final_snapshot,
        )
    finally:
        abort.stop.set()
        if worker.is_alive():
            abort.abort()
        if on_abort_hook is not None:
            on_abort_hook(None)
        record("stream_closed", reader_stopped=not worker.is_alive())


class _Box:
    """Reader result, guarded because the main thread only polls the worker."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_code: int | None = None
        self._http_body = ""
        self._protocol: str | None = None
        self._transport: str | None = None
        self._raw: Any = None
        self._has_raw = False

    def set_http(self, code: int, body: str) -> None:
        with self._lock:
            self._http_code = code
            self._http_body = body

    def set_protocol(self, kind: str) -> None:
        with self._lock:
            self._protocol = kind

    def set_transport(self, kind: str) -> None:
        with self._lock:
            self._transport = kind

    def set_raw(self, raw: Any) -> None:
        with self._lock:
            self._raw = raw
            self._has_raw = True

    def has_raw(self) -> bool:
        with self._lock:
            return self._has_raw

    def outcome(self) -> tuple[str, Any]:
        with self._lock:
            if self._http_code is not None:
                return "http", {"http_code": self._http_code, "http_body": self._http_body}
            if self._protocol is not None:
                return "protocol", self._protocol
            if self._transport is not None:
                return "transport", self._transport
            if self._has_raw:
                return "ok", self._raw
        return "transport", "stream_unknown_failure"


class _Metrics:
    """Monotonic stream timing; counts and correlation IDs, never fragments."""

    def __init__(self, start: float, exchange_id: str, *, raw_outcome_names: bool = False) -> None:
        self._lock = threading.Lock()
        self._start = start
        self._exchange_id = exchange_id
        self._raw_outcome_names = raw_outcome_names
        self._correlation: dict[str, str] = {"x_client_request_id": exchange_id}
        self._first_event_ms: float | None = None
        self._first_output_ms: float | None = None
        self._last_output_at = start
        self._last_output_ms: float | None = None
        self._max_idle_ms = 0.0
        self._counts: dict[str, int] = {
            "sse_events": 0,
            "heartbeat_events": 0,
            "assistant_chars": 0,
            "thought_chars": 0,
            "tool_chars": 0,
        }
        self._headers_ms: float | None = None
        self._outcome = "unknown"

    def headers(self, headers: Any = None, *, reset_idle: bool = False) -> float:
        now = time.monotonic()
        with self._lock:
            self._headers_ms = round((now - self._start) * 1000, 3)
            if reset_idle:
                self._last_output_at = now
            if headers is not None:
                for header, key in _CORRELATION_HEADERS.items():
                    raw = headers.get(header)
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    value = redact_provider_text(raw.strip(), limit=256)
                    if value is not None:
                        self._correlation[key] = value
            return self._headers_ms

    def headers_received(self) -> bool:
        with self._lock:
            return self._headers_ms is not None

    def frame(
        self,
        now: float,
        counts: Mapping[str, int],
        *,
        comments: int,
        frames: int,
    ) -> dict[str, object]:
        progress = sum(value for value in counts.values() if value > 0)
        with self._lock:
            if self._first_event_ms is None:
                self._first_event_ms = round((now - self._start) * 1000, 3)
            if progress > 0:
                idle = round((now - self._last_output_at) * 1000, 3)
                self._max_idle_ms = max(self._max_idle_ms, idle)
                if self._first_output_ms is None:
                    self._first_output_ms = round((now - self._start) * 1000, 3)
                self._last_output_at = now
                self._last_output_ms = round((now - self._start) * 1000, 3)
            for key, value in counts.items():
                if isinstance(value, int) and not isinstance(value, bool) and value:
                    self._counts[key] = self._counts.get(key, 0) + value
            self._counts["sse_events"] += 1
            self._counts["heartbeat_events"] = comments
            self._counts["parsed_frames"] = frames
            return {
                **self._counts,
                "first_event_ms": self._first_event_ms,
                "first_output_ms": self._first_output_ms,
                "last_output_ms": self._last_output_ms,
                "max_idle_ms": self._max_idle_ms,
            }

    def comments(self, count: int) -> None:
        with self._lock:
            self._counts["heartbeat_events"] = count

    def first_event_ms(self) -> float | None:
        with self._lock:
            return self._first_event_ms

    def last_output_at(self) -> float:
        with self._lock:
            return self._last_output_at

    def set_outcome(self, outcome: str) -> None:
        with self._lock:
            self._outcome = outcome

    def snapshot(self, *, reader_stopped: bool) -> dict[str, object]:
        now = time.monotonic()
        with self._lock:
            idle = round((now - self._last_output_at) * 1000, 3)
            self._max_idle_ms = max(self._max_idle_ms, idle)
            outcome_name = (
                self._outcome if self._raw_outcome_names else _protocol_outcome(self._outcome)
            )
            return {
                "stream": True,
                **self._counts,
                "headers_ms": self._headers_ms,
                "first_event_ms": self._first_event_ms,
                "first_output_ms": self._first_output_ms,
                "last_output_ms": self._last_output_ms,
                "max_idle_ms": self._max_idle_ms,
                "duration_ms": round((now - self._start) * 1000, 3),
                "reader_stopped": reader_stopped,
                "stream_outcome": outcome_name,
                "exchange_id": self._exchange_id,
                **self._correlation,
            }


class _Abort:
    """Abort flag plus the local connection/response handles."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stop = threading.Event()
        self._connection: Any = None
        self._response: Any = None
        self._socket: socket.socket | None = None

    def attach_connection(self, connection: Any) -> None:
        with self._lock:
            self._connection = connection

    def attach_response(self, response: Any) -> None:
        sock = _response_socket(response)
        with self._lock:
            self._response = response
            self._socket = sock

    def abort(self) -> None:
        self.stop.set()
        with self._lock:
            sock = self._socket
            response = self._response
            connection = self._connection
        _close_socket(sock)
        if response is None and connection is not None:
            conn_sock = getattr(connection, "sock", None)
            if isinstance(conn_sock, socket.socket):
                _close_socket(conn_sock)
            with contextlib.suppress(OSError, ValueError):
                connection.close()


def _tracking_opener(abort: _Abort) -> urllib.request.OpenerDirector:
    """An opener whose connections are reachable before response headers."""

    class TrackedHTTPConnection(http.client.HTTPConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            abort.attach_connection(self)

        def connect(self) -> None:
            super().connect()
            if abort.stop.is_set():
                self.close()
                raise OSError("stream_cancelled_before_headers")

    class TrackedHTTPSConnection(http.client.HTTPSConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            abort.attach_connection(self)

        def connect(self) -> None:
            super().connect()
            if abort.stop.is_set():
                self.close()
                raise OSError("stream_cancelled_before_headers")

    class TrackedHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(TrackedHTTPConnection, req)

    class TrackedHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(
                TrackedHTTPSConnection,
                req,
                context=self._context,  # type: ignore[attr-defined]
            )

    return urllib.request.build_opener(TrackedHTTPHandler, TrackedHTTPSHandler)


def _status_of(response: Any) -> int:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(response, "getcode", None)
    if callable(getcode):
        code = getcode()
        if isinstance(code, int):
            return code
    return 0


def _require_event_stream(response: Any) -> None:
    headers = getattr(response, "headers", None)
    raw = headers.get("Content-Type", "") if headers is not None else ""
    content_type = raw if isinstance(raw, str) else ""
    if "text/event-stream" not in content_type.lower():
        raise StreamProtocolError("stream_content_type_invalid")


def _read_status_body(response: Any, *, limit: int) -> str:
    try:
        raw = response.read(limit)
    except (OSError, http.client.HTTPException):
        return ""
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""


def _http_error_body(exc: urllib.error.HTTPError, *, limit: int) -> str:
    try:
        raw = exc.read(limit)
    except (OSError, http.client.HTTPException):
        return ""
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""


def _response_socket(response: Any) -> socket.socket | None:
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    return sock if isinstance(sock, socket.socket) else None


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


def _origin_for(kind: str, detail: Any, snapshot: StreamSnapshot) -> str:
    if snapshot.error_details is not None:
        origin = snapshot.error_details.get("origin")
        if isinstance(origin, str) and origin:
            return origin
    if kind == "http":
        return "http"
    if kind == "protocol":
        return "parse"
    if kind == "cancelled":
        return "cancelled"
    if kind == "transport":
        return (
            "timeout"
            if detail
            in {
                "TimeoutError",
                "stream_total_timeout",
                "stream_first_event_timeout",
                "stream_idle_timeout",
            }
            else "transport"
        )
    if kind == "watchdog":
        return "timeout"
    return "none"


def _journal_fields(metrics: Mapping[str, Any]) -> dict[str, object]:
    return {key: value for key, value in metrics.items() if key in _JOURNAL_KEYS}


def _protocol_outcome(kind: str) -> str:
    return {
        "ok": "completed",
        "protocol": "protocol_error",
        "http": "http_error",
        "transport": "transport_error",
        "cancelled": "cancelled",
        "watchdog": "watchdog",
    }.get(kind, kind)


__all__ = [
    "JOIN_GRACE_SECONDS",
    "MAX_BUFFER",
    "MAX_EVENTS",
    "POLL_SECONDS",
    "READ_SIZE",
    "SSEDecoder",
    "exchange_json",
    "exchange_sse",
]
