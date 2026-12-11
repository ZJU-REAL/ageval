"""Shared stream contracts, clock ceilings, content-idle watch, and stall retry."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from ageval.evidence.redaction import IncrementalTextRedactor
from ageval.model import ModelConfigError, ModelSpec
from ageval.runtime.clocks import ClockError, clock_seconds

EventHook = Callable[[str, Mapping[str, Any]], None]


def utc_at() -> str:
    """UTC timestamp with millisecond precision and a ``Z`` suffix."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


@dataclass(frozen=True, slots=True)
class StreamSnapshot:
    """Best-effort partial turn for an error result or an aborted model turn."""

    text: str = ""
    thought: str = ""
    tool_calls: tuple[dict[str, object], ...] = ()
    usage: dict[str, object] | None = None
    stop_reason: str | None = None
    status: str | None = None
    events: tuple[dict[str, object], ...] = ()
    error_details: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class StreamOutcome:
    """One exchange result. ``detail`` is provider-shaped only for ``ok``."""

    kind: str
    detail: Any = None
    metrics: dict[str, object] = field(default_factory=dict)
    snapshot: StreamSnapshot = field(default_factory=StreamSnapshot)


class StreamConsumer(Protocol):
    """Provider-specific frame folder consumed by :func:`exchange_sse`."""

    done: bool

    def feed(self, frame: str, *, at: str) -> dict[str, int]: ...

    def finish(self) -> Any: ...

    def snapshot(self) -> StreamSnapshot: ...


class DeltaSink(Protocol):
    """Live per-fragment sink (activity log, progress journal, or a no-op)."""

    def append(
        self,
        channel: str,
        text: str,
        *,
        tool_index: int | None = None,
        tool_call_id: str | None = None,
    ) -> None: ...


class StreamProgressJournal:
    """Append-only timing/count journal under a raw-collection directory.

    Never writes fragments, headers, or credential material. Each line carries
    the exchange id so repeated invokes sharing one directory stay separable.
    """

    def __init__(self, collect_dir: str | None) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._handle: Any = None
        self.exchange_id = uuid4().hex
        if collect_dir:
            self._path = Path(collect_dir) / "stream-progress.jsonl"
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("a", encoding="utf-8")

    def __call__(self, event: str, fields: Mapping[str, Any]) -> None:
        if self._handle is None:
            return
        row = {
            "at": utc_at(),
            "exchange_id": self.exchange_id,
            "event": event,
            **dict(fields),
        }
        with self._lock:
            self._handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            self._handle.flush()

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                self._handle.close()
                self._handle = None


def exchange_ceiling(watchdog: float, invoke_timeout: float) -> tuple[float, bool]:
    """Return ``(total_timeout, watchdog_owns_ceiling)`` for one HTTP exchange."""
    join_for = watchdog
    try:
        invoke_cap = float(invoke_timeout)
    except (TypeError, ValueError):
        invoke_cap = watchdog
    watchdog_ceiling = True
    if invoke_cap > 0 and invoke_cap < watchdog:
        join_for = invoke_cap
        watchdog_ceiling = False
    return join_for, watchdog_ceiling


def http_timeout_seconds(timeout: float | None, *, prefix: str = "http") -> float:
    """Positive HTTP clock from the shared clock table. Zero is rejected."""
    try:
        return clock_seconds("timeout", timeout)
    except ClockError as exc:
        msg = f"{prefix}_timeout_invalid:{timeout!r}"
        raise ValueError(msg) from exc


def transport_clocks(spec: ModelSpec, *, prefix: str) -> tuple[float, float]:
    """``(http_timeout, watchdog)`` from the shared clock table."""
    try:
        http_timeout = clock_seconds("timeout", spec.timeout)
    except ClockError as exc:
        msg = f"{prefix}_timeout_invalid:{spec.timeout!r}"
        raise ModelConfigError(msg) from exc
    try:
        watchdog = clock_seconds("watchdog", spec.watchdog)
    except ClockError as exc:
        msg = f"{prefix}_watchdog_invalid:{spec.watchdog!r}"
        raise ModelConfigError(msg) from exc
    return http_timeout, watchdog


class ContentIdleWatch:
    """Invoke ``on_expire`` when no useful token arrives within ``seconds``.

    Used for streaming readers whose underlying socket timeout resets on
    keepalive comments or empty deltas. Calling ``on_expire`` (typically closing
    the HTTP client socket via ``SHUT_RDWR``) wakes the blocked reader thread.
    """

    def __init__(
        self,
        on_expire: Callable[[], None],
        seconds: float,
        *,
        thread_name: str = "ageval-content-idle",
    ) -> None:
        self._on_expire = on_expire
        self._seconds = seconds
        self._thread_name = thread_name
        self._cond = threading.Condition()
        self._deadline = 0.0
        self._started = False
        self._stop = False
        self._expired = False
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
                name=self._thread_name,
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
        """True when the current line arrived inside the budget."""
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
        """Stop the timer before closing the response body, then join it."""
        thread: threading.Thread | None
        with self._cond:
            self._stop = True
            if not self._expired:
                if self._seen_open and time.monotonic() < self._deadline:
                    self._settled = True
                elif self._started and time.monotonic() >= self._deadline:
                    self._expired = True
            self._cond.notify()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _run(self) -> None:
        should_close = False
        with self._cond:
            while not self._stop and not self._settled:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    self._expired = True
                    should_close = True
                    break
                self._cond.wait(remaining)
            should_close = should_close and not self._settled
        if should_close:
            self._on_expire()


def run_with_stall_retry[T](
    call: Callable[[], T],
    *,
    stall: Any,
    retryable_types: tuple[type[BaseException], ...],
    failure_reason: Callable[[BaseException], str],
    exhausted_factory: Callable[[str], BaseException],
    claim: bool = True,
) -> T:
    """Run ``call`` under a parent ``UpstreamStall`` budget."""
    if stall is not None and claim:
        stall.claim()
    failed = False
    while True:
        try:
            result = call()
        except retryable_types as exc:
            failed = True
            reason = failure_reason(exc)
            if stall is None or stall.disabled or not stall.note_failure(reason):
                if stall is not None and not stall.disabled:
                    raise exhausted_factory(reason) from exc
                raise
            stall.wait()
            continue
        if failed and stall is not None:
            stall.end_resumed()
        return result


def redact_stream_events(
    events: Sequence[Mapping[str, Any]],
    sentinels: tuple[str, ...],
) -> tuple[dict[str, Any], ...]:
    """Keep fragment context when invocation text events are sealed after transport."""
    redactors: dict[str, IncrementalTextRedactor] = {}
    last: dict[str, int] = {}
    output: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "text" or not isinstance(event.get("text"), str):
            output.append(dict(event))
            continue
        channel = str(event.get("channel") or "assistant")
        last[channel] = len(output)
        redactor = redactors.setdefault(channel, IncrementalTextRedactor(extra_sentinels=sentinels))
        text = redactor.feed(event["text"])
        output.append({**dict(event), "text": text})
    for channel, redactor in redactors.items():
        text = redactor.feed("", final=True)
        if text:
            output[last[channel]]["text"] = str(output[last[channel]]["text"]) + text
    return tuple(output)


def write_exchange_artifacts(collect_dir: str, payload: Mapping[str, Any], raw: Any) -> None:
    """Persist request.json and response.json into a raw collection directory."""
    out = Path(collect_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "request.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (out / "response.json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


__all__ = [
    "ContentIdleWatch",
    "DeltaSink",
    "EventHook",
    "StreamConsumer",
    "StreamOutcome",
    "StreamProgressJournal",
    "StreamSnapshot",
    "exchange_ceiling",
    "http_timeout_seconds",
    "redact_stream_events",
    "run_with_stall_retry",
    "transport_clocks",
    "utc_at",
    "write_exchange_artifacts",
]
