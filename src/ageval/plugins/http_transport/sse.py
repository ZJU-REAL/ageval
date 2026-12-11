"""Incremental stdlib HTTP/SSE transport shared by first-party HTTP executors."""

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
_TIMEOUT_DETAILS = frozenset(
    {"TimeoutError", "stream_total_timeout", "stream_first_event_timeout", "stream_idle_timeout"}
)
_PROTOCOL_OUTCOMES = {
    "ok": "completed",
    "protocol": "protocol_error",
    "http": "http_error",
    "transport": "transport_error",
    "cancelled": "cancelled",
    "watchdog": "watchdog",
}
_ORIGINS = {"http": "http", "protocol": "parse", "cancelled": "cancelled", "watchdog": "timeout"}


class SSEDecoder:
    """Incremental UTF-8/SSE framing with bounded buffers."""

    def __init__(self, *, strict_eof: bool = False) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._strict_eof = strict_eof
        self._pending = ""
        self._data: list[str] = []
        self._frame_size = 0
        self.comments = 0
        self.frames = 0

    def feed(self, chunk: bytes, *, final: bool = False) -> list[str]:
        self._pending += self._decoder.decode(chunk, final=final)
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
        if not line:
            if self._data:
                frames.append("\n".join(self._data))
                self.frames += 1
            self._data.clear()
            self._frame_size = 0
        elif line.startswith(":"):
            self.comments += 1
        elif line.startswith("data:"):
            value = line[5:].removeprefix(" ")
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
    result: list[tuple[str, Any]] = []

    def _post() -> None:
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as resp:
                result.append(("ok", json.loads(resp.read().decode("utf-8"))))
        except urllib.error.HTTPError as exc:
            body = _read_body(exc, http_error_limit)
            result.append(("http", {"http_code": exc.code, "http_body": body}))
            exc.close()
        except json.JSONDecodeError:
            result.append(("protocol", "bad_json"))
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            result.append(("transport", type(exc).__name__))

    worker = threading.Thread(target=_post, name=thread_name, daemon=True)
    worker.start()
    deadline = time.monotonic() + total_timeout
    while worker.is_alive():
        if cancel is not None and cancel.is_set():
            return "cancelled", None
        if (remaining := deadline - time.monotonic()) <= 0:
            break
        worker.join(min(0.05, remaining))
    if cancel is not None and cancel.is_set():
        return "cancelled", None
    if worker.is_alive():
        return ("watchdog", None) if watchdog_ceiling else ("transport", "TimeoutError")
    return result[0] if result else ("ok", None)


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
    box_lock = threading.Lock()
    box_result: list[tuple[str, Any]] = []
    exchange_key = exchange_id or uuid4().hex
    metrics = _Metrics(start, exchange_key, raw_outcome_names=raw_outcome_names)
    decoder = SSEDecoder(strict_eof=strict_eof)
    if not req.has_header("x-client-request-id"):
        req.add_header("x-client-request-id", exchange_key)
    if on_abort_hook is not None:
        on_abort_hook(abort.abort)

    def _set_outcome(kind: str, detail: Any) -> None:
        with box_lock:
            box_result[:] = [(kind, detail)]

    def record(event: str, **fields: Any) -> None:
        if on_event is not None:
            on_event(event, {"exchange_started_ms": 0.0, **fields})

    def redact_body(raw_body: str) -> str:
        return (
            redact_text(raw_body, extra_sentinels=redaction_sentinels)
            if redaction_sentinels
            else raw_body
        )

    def consume(frames: list[str]) -> bool:
        for frame in frames:
            if abort.stop.is_set():
                return True
            counts = consumer.feed(frame, at=utc_at())
            snap = metrics.frame(
                time.monotonic(), counts, comments=decoder.comments, frames=decoder.frames
            )
            if on_progress is not None and any(v > 0 for v in counts.values()):
                on_progress(False)
            record("sse", **snap, done=consumer.done)
            if consumer.done:
                _set_outcome("ok", consumer.finish())
                return True
        return False

    def reader() -> None:
        try:
            open_t = min(http_timeout, total_timeout) if idle_starts_at_headers else http_timeout
            with _tracking_opener(abort).open(req, timeout=open_t) as resp:
                status = _status_of(resp)
                abort.attach_response(resp)
                if abort.stop.is_set():
                    return
                hdr_ms = metrics.headers(
                    getattr(resp, "headers", None), reset_idle=idle_starts_at_headers
                )
                record("headers", http_status=status, headers_ms=hdr_ms)
                if status != 200:
                    body = redact_body(_read_body(resp, http_error_limit))
                    _set_outcome("http", {"http_code": status, "http_body": body})
                    return
                _require_event_stream(resp)
                while not abort.stop.is_set() and (chunk := resp.read1(READ_SIZE)):
                    frames = decoder.feed(chunk)
                    metrics.set_comments(decoder.comments)
                    if consume(frames):
                        return
                if abort.stop.is_set():
                    return
                frames = decoder.feed(b"", final=True)
                metrics.set_comments(decoder.comments)
                if not consume(frames):
                    _set_outcome("ok", consumer.finish())
        except urllib.error.HTTPError as exc:
            metrics.headers(getattr(exc, "headers", None), reset_idle=False)
            body = redact_body(_read_body(exc, http_error_limit))
            _set_outcome("http", {"http_code": exc.code, "http_body": body})
            exc.close()
        except StreamProtocolError as exc:
            _set_outcome("protocol", exc.kind)
        except UnicodeDecodeError:
            _set_outcome("protocol", "stream_utf8_invalid")
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            _set_outcome("transport", type(exc).__name__)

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
                kind, detail = (
                    ("watchdog", None) if watchdog_ceiling else ("transport", timeout_detail)
                )
                break
            first_ev, hdr_ok, last_out = metrics.watchdog_state()
            if (
                first_event_timeout is not None
                and first_ev is None
                and now - start >= first_event_timeout
            ):
                kind, detail = "transport", "stream_first_event_timeout"
                break
            if (
                idle_timeout is not None
                and (not idle_starts_at_headers or hdr_ok)
                and now - last_out >= idle_timeout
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
            with box_lock:
                kind, detail = (
                    box_result[0] if box_result else ("transport", "stream_unknown_failure")
                )
        if on_progress is not None:
            on_progress(True)
        final_snapshot = consumer.snapshot()
        final_metrics = metrics.snapshot(outcome=kind, reader_stopped=not worker.is_alive())
        final_metrics["error_origin"] = _origin_for(kind, detail, final_snapshot)
        record("finished", **{k: v for k, v in final_metrics.items() if k in _JOURNAL_KEYS})
        return StreamOutcome(
            kind=kind, detail=detail, metrics=final_metrics, snapshot=final_snapshot
        )
    finally:
        abort.stop.set()
        if worker.is_alive():
            abort.abort()
        if on_abort_hook is not None:
            on_abort_hook(None)
        record("stream_closed", reader_stopped=not worker.is_alive())


class _Metrics:
    """Monotonic stream timing, counts, and correlation IDs."""

    def __init__(self, start: float, exchange_id: str, *, raw_outcome_names: bool = False) -> None:
        self._lock = threading.Lock()
        self._start = start
        self._exchange_id = exchange_id
        self._raw = raw_outcome_names
        self._corr: dict[str, str] = {"x_client_request_id": exchange_id}
        self._last_output_at = start
        self._headers_ms: float | None = None
        self._timing: dict[str, float | None] = {
            "first_event_ms": None,
            "first_output_ms": None,
            "last_output_ms": None,
            "max_idle_ms": 0.0,
        }
        self._counts: dict[str, int] = {
            "sse_events": 0,
            "heartbeat_events": 0,
            "assistant_chars": 0,
            "thought_chars": 0,
            "tool_chars": 0,
        }

    def _ms(self, now: float) -> float:
        return round((now - self._start) * 1000, 3)

    def headers(self, headers: Any = None, *, reset_idle: bool = False) -> float:
        now = time.monotonic()
        with self._lock:
            self._headers_ms = self._ms(now)
            if reset_idle:
                self._last_output_at = now
            if headers is not None:
                for hdr, key in _CORRELATION_HEADERS.items():
                    raw = headers.get(hdr)
                    if (
                        isinstance(raw, str)
                        and raw.strip()
                        and (val := redact_provider_text(raw.strip(), limit=256)) is not None
                    ):
                        self._corr[key] = val
            return self._headers_ms

    def frame(
        self, now: float, counts: Mapping[str, int], *, comments: int, frames: int
    ) -> dict[str, object]:
        progress = sum(v for v in counts.values() if v > 0)
        with self._lock:
            elapsed = self._ms(now)
            if self._timing["first_event_ms"] is None:
                self._timing["first_event_ms"] = elapsed
            if progress > 0:
                idle = round((now - self._last_output_at) * 1000, 3)
                self._timing["max_idle_ms"] = max(self._timing["max_idle_ms"] or 0.0, idle)
                if self._timing["first_output_ms"] is None:
                    self._timing["first_output_ms"] = elapsed
                self._last_output_at = now
                self._timing["last_output_ms"] = elapsed
            for k, v in counts.items():
                if isinstance(v, int) and not isinstance(v, bool) and v:
                    self._counts[k] = self._counts.get(k, 0) + v
            self._counts["sse_events"] += 1
            self._counts["heartbeat_events"] = comments
            self._counts["parsed_frames"] = frames
            return {**self._counts, **self._timing}

    def set_comments(self, count: int) -> None:
        with self._lock:
            self._counts["heartbeat_events"] = count

    def watchdog_state(self) -> tuple[float | None, bool, float]:
        with self._lock:
            return (
                self._timing["first_event_ms"],
                self._headers_ms is not None,
                self._last_output_at,
            )

    def snapshot(self, *, outcome: str, reader_stopped: bool) -> dict[str, object]:
        now = time.monotonic()
        with self._lock:
            idle = round((now - self._last_output_at) * 1000, 3)
            self._timing["max_idle_ms"] = max(self._timing["max_idle_ms"] or 0.0, idle)
            return {
                "stream": True,
                **self._counts,
                "headers_ms": self._headers_ms,
                **self._timing,
                "duration_ms": self._ms(now),
                "reader_stopped": reader_stopped,
                "stream_outcome": outcome
                if self._raw
                else _PROTOCOL_OUTCOMES.get(outcome, outcome),
                "exchange_id": self._exchange_id,
                **self._corr,
            }


class _Abort:
    """Abort flag plus connection/response handles for immediate socket shutdown."""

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
        sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
        with self._lock:
            self._response = response
            self._socket = sock if isinstance(sock, socket.socket) else None

    def abort(self) -> None:
        self.stop.set()
        with self._lock:
            sock, response, conn = self._socket, self._response, self._connection
        _close_socket(sock)
        if response is None and conn is not None:
            if isinstance(conn_sock := getattr(conn, "sock", None), socket.socket):
                _close_socket(conn_sock)
            with contextlib.suppress(OSError, ValueError):
                conn.close()


def _tracking_opener(abort: _Abort) -> urllib.request.OpenerDirector:
    class _TrackedMixin:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            abort.attach_connection(self)

        def connect(self) -> None:
            super().connect()  # type: ignore[misc]
            if abort.stop.is_set():
                self.close()  # type: ignore[attr-defined]
                raise OSError("stream_cancelled_before_headers")

    class _HTTPConn(_TrackedMixin, http.client.HTTPConnection):
        pass

    class _HTTPSConn(_TrackedMixin, http.client.HTTPSConnection):
        pass

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(_HTTPConn, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(_HTTPSConn, req, context=self._context)  # type: ignore[attr-defined]

    return urllib.request.build_opener(_HTTPHandler, _HTTPSHandler)


def _status_of(response: Any) -> int:
    if isinstance(status := getattr(response, "status", None), int):
        return status
    if callable(gc := getattr(response, "getcode", None)) and isinstance(code := gc(), int):
        return code
    return 0


def _require_event_stream(response: Any) -> None:
    headers = getattr(response, "headers", None)
    raw = headers.get("Content-Type", "") if headers is not None else ""
    if "text/event-stream" not in (raw if isinstance(raw, str) else "").lower():
        raise StreamProtocolError("stream_content_type_invalid")


def _read_body(stream: Any, limit: int) -> str:
    try:
        raw = stream.read(limit)
    except (OSError, http.client.HTTPException):
        return ""
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


def _origin_for(kind: str, detail: Any, snapshot: StreamSnapshot) -> str:
    if (
        snapshot.error_details
        and isinstance(origin := snapshot.error_details.get("origin"), str)
        and origin
    ):
        return origin
    if kind == "transport":
        return "timeout" if detail in _TIMEOUT_DETAILS else "transport"
    return _ORIGINS.get(kind, "none")
