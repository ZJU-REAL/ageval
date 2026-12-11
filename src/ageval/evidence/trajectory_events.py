"""Strongly typed trajectory event builder & normalization primitives.

Pure Python stdlib module (zero ``ageval`` imports) so it can be imported on
the host via ``ageval.evidence.trajectory`` or uploaded standalone into box
worker environments without installing ``ageval`` Core.

All events emitted follow ``ageval.trajectory.event/1``. Folded turn-row
builders mirror the Core ``trajectory.jsonl`` writer contract.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

EVENT_SCHEMA_VERSION: Final[str] = "ageval.trajectory.event/1"
DEFAULT_TEXT_CLIP: Final[int] = 8_000

TextChannel = Literal["user", "thought", "assistant", "system", "exit"]
ToolPhase = Literal["start", "update"]
type TrajectoryEvent = dict[str, Any]
type TurnRow = dict[str, Any]

_ELAPSED_KEYS: Final[tuple[str, ...]] = (
    "elapsed_ms",
    "elapsedMs",
    "duration_ms",
    "durationMs",
)
_STARTED_KEYS: Final[tuple[str, ...]] = ("started_at", "startedAt")
_ENDED_KEYS: Final[tuple[str, ...]] = ("ended_at", "endedAt")
_AT_KEYS: Final[tuple[str, ...]] = ("timestamp", "created_at", "started_at", "at")
_VENDOR_AT_KEYS: Final[tuple[str, ...]] = ("timestamp", "created_at", "started_at")


# ---------------------------------------------------------------------------
# Timestamp & elapsed_ms normalization
# ---------------------------------------------------------------------------


def parse_iso(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp string into an aware UTC ``datetime``."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_iso(value: datetime) -> str:
    """Format an aware ``datetime`` as canonical UTC ISO-8601 with ``Z``."""
    utc = value.astimezone(UTC)
    stamp = utc.strftime("%Y-%m-%dT%H:%M:%S")
    micros = utc.microsecond
    if micros:
        stamp = f"{stamp}.{micros:06d}".rstrip("0")
    return stamp + "Z"


def utc_now_iso() -> str:
    """Current UTC wall-clock formatted as canonical ISO-8601 with ``Z``."""
    return format_iso(datetime.now(UTC))


def coerce_iso(value: object) -> str | None:
    """Parse and re-format an ISO-8601 timestamp string, or return ``None``."""
    parsed = parse_iso(value)
    if parsed is None:
        return None
    return format_iso(parsed)


def epoch_to_iso(value: object) -> str | None:
    """Convert an epoch timestamp (seconds or milliseconds) to canonical UTC ISO."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    ms = float(value)
    if ms < 1e11:
        ms *= 1000.0
    try:
        parsed = datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return format_iso(parsed)


def coerce_elapsed_ms(value: object) -> float | None:
    """Validate a finite non-negative millisecond duration, rejecting ``bool``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def iso_delta_ms(started: object, ended: object) -> float | None:
    """Compute elapsed milliseconds between two ISO timestamps (clamped >= 0)."""
    a = parse_iso(started)
    b = parse_iso(ended)
    if a is None or b is None:
        return None
    delta = (b - a).total_seconds() * 1000.0
    if delta < 0:
        return 0.0
    return round(delta, 3)


def delta_epoch_ms(start: float | None, end: object) -> float | None:
    """Compute positive elapsed milliseconds between two numeric epoch ms values."""
    if start is None or isinstance(end, bool) or not isinstance(end, int | float):
        return None
    if not math.isfinite(end):
        return None
    delta = float(end) - float(start)
    if delta <= 0:
        return None
    return round(delta, 3)


def _first_nonempty_str(sources: Sequence[object], keys: tuple[str, ...]) -> str | None:
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        for key in keys:
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def first_elapsed_ms(*sources: object) -> float | None:
    """Return the first valid elapsed/duration ms value across *sources*."""
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        for key in _ELAPSED_KEYS:
            elapsed = coerce_elapsed_ms(src.get(key))
            if elapsed is not None:
                return elapsed
    return None


def coerce_event_at(*sources: object, prefer_epoch: bool = False) -> str | None:
    """Extract an event timestamp across *sources* (vendor clock before receive ``at``)."""
    if not prefer_epoch:
        return _first_nonempty_str(sources, _AT_KEYS)
    strings: list[str] = []
    epoch_iso: str | None = None
    receive: str | None = None
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        for key in _VENDOR_AT_KEYS:
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                strings.append(val.strip())
        iso = epoch_to_iso(src.get("time"))
        if iso and epoch_iso is None:
            epoch_iso = iso
        at = src.get("at")
        if isinstance(at, str) and at.strip() and receive is None:
            receive = at.strip()
    if strings:
        return strings[0]
    return epoch_iso or receive


@dataclass(frozen=True, slots=True)
class EventTiming:
    """Normalized timing metadata attachable to any trajectory event."""

    at: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    elapsed_ms: float | None = None

    def apply(self, target: TrajectoryEvent) -> None:
        if isinstance(self.at, str) and self.at.strip():
            target["at"] = self.at.strip()
        if isinstance(self.started_at, str) and self.started_at.strip():
            target["started_at"] = self.started_at.strip()
        if isinstance(self.ended_at, str) and self.ended_at.strip():
            target["ended_at"] = self.ended_at.strip()
        elapsed = coerce_elapsed_ms(self.elapsed_ms)
        if elapsed is not None:
            target["elapsed_ms"] = elapsed


def extract_timing(
    *sources: object,
    at_sources: Sequence[object] | None = None,
    prefer_epoch: bool = False,
    last_ended: bool = False,
) -> EventTiming:
    """Extract normalized ``EventTiming`` from one or more vendor dicts."""
    at_pool = tuple(at_sources) if at_sources is not None else sources
    at = (
        _first_nonempty_str(at_pool, ("at",))
        if at_sources is not None
        else coerce_event_at(*at_pool, prefer_epoch=prefer_epoch)
    )
    elapsed = first_elapsed_ms(*sources)
    started = _first_nonempty_str(sources, _STARTED_KEYS)
    ended: str | None = None
    if last_ended:
        for src in sources:
            if not isinstance(src, Mapping):
                continue
            cand = _first_nonempty_str((src,), _ENDED_KEYS)
            if cand is not None:
                ended = cand
    else:
        ended = _first_nonempty_str(sources, _ENDED_KEYS)
    return EventTiming(at=at, started_at=started, ended_at=ended, elapsed_ms=elapsed)


# ---------------------------------------------------------------------------
# Usage, argument, tool-kind & payload normalization
# ---------------------------------------------------------------------------


def _first_int(raw: Mapping[str, object], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        val = raw.get(key)
        if isinstance(val, bool):
            continue
        if isinstance(val, int | float) and math.isfinite(val):
            return int(val)
    return None


def normalize_usage(raw: Mapping[str, object]) -> dict[str, int]:
    """Normalize snake_case / camelCase token counters into canonical keys."""
    out: dict[str, int] = {}
    inp = _first_int(raw, ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"))
    outp = _first_int(
        raw, ("output_tokens", "outputTokens", "completion_tokens", "completionTokens")
    )
    cache = _first_int(raw, ("cache_read_tokens", "cacheReadTokens", "cached_tokens"))
    reason = _first_int(raw, ("reasoning_tokens", "reasoningTokens"))
    if inp is not None:
        out["input_tokens"] = inp
    if outp is not None:
        out["output_tokens"] = outp
    if inp is not None or outp is not None:
        out["total_tokens"] = (inp or 0) + (outp or 0)
    if cache is not None:
        out["cache_read_tokens"] = cache
    if reason is not None:
        out["reasoning_tokens"] = reason
    return out


def sum_usage(usages: Sequence[Mapping[str, object]]) -> dict[str, int] | None:
    """Sum normalized per-step usage dicts; returns ``None`` when none present."""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "reasoning_tokens": 0,
    }
    seen = False
    for raw in usages:
        part = normalize_usage(raw)
        if not part:
            continue
        seen = True
        for key in totals:
            val = part.get(key)
            if isinstance(val, int):
                totals[key] += val
    if not seen:
        return None
    out = {k: v for k, v in totals.items() if v or k in {"input_tokens", "output_tokens"}}
    out["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    return out


def parse_tool_args(
    value: object,
    *,
    fallback_key: str | None = None,
) -> dict[str, object]:
    """Coerce a dict or JSON-object string into a plain ``dict[str, object]``."""
    if isinstance(value, Mapping):
        return {str(k): v for k, v in value.items()}
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {fallback_key: value} if fallback_key else {}
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items()}
    return {}


def infer_tool_kind(name: str) -> str:
    """Infer canonical ``tool_kind`` (execute/read/edit/other) from a tool name."""
    lowered = name.lower()
    if any(token in lowered for token in ("bash", "shell", "exec", "python")):
        return "execute"
    if any(token in lowered for token in ("read", "cat", "view")):
        return "read"
    if any(token in lowered for token in ("write", "edit", "str_replace")):
        return "edit"
    return "other"


def clip_text(text: str, *, limit: int | None = DEFAULT_TEXT_CLIP, tail: bool = False) -> str:
    """Bound text length to *limit* characters (prefix by default, or suffix if *tail*)."""
    if limit is None or limit <= 0 or len(text) <= limit:
        return text
    return text[-limit:] if tail else text[:limit]


def clip_payload(
    raw: Mapping[str, object],
    *,
    limit: int = DEFAULT_TEXT_CLIP,
) -> dict[str, object]:
    """Bound serialized size of an opaque vendor payload dict."""
    try:
        blob = json.dumps(raw, ensure_ascii=False, default=str)
    except TypeError:
        return {"repr": str(raw)[:limit]}
    if len(blob) <= limit:
        return dict(raw)
    return {"clipped": True, "preview": blob[:limit]}


def stringify_value(value: object) -> str:
    """Serialize *value* as string (JSON for containers, str fallback)."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError:
        return str(value)


# ---------------------------------------------------------------------------
# Stateless ``ageval.trajectory.event/1`` builders
# ---------------------------------------------------------------------------


def build_text_event(
    *,
    seq: int,
    source: str,
    channel: TextChannel,
    text: str,
    session_id: str | None = None,
    timing: EventTiming | None = None,
    clip: int | None = None,
) -> TrajectoryEvent:
    """Build a ``kind='text'`` event on ``ageval.trajectory.event/1``."""
    event: TrajectoryEvent = {
        "schema": EVENT_SCHEMA_VERSION,
        "seq": seq,
        "session_id": session_id,
        "source": source,
        "kind": "text",
        "channel": channel,
        "text": clip_text(text, limit=clip),
    }
    if timing is not None:
        timing.apply(event)
    return event


def build_tool_event(
    *,
    seq: int,
    source: str,
    phase: ToolPhase,
    tool_call_id: str,
    session_id: str | None = None,
    title: str | None = None,
    function_name: str | None = None,
    tool_kind: str | None = None,
    status: str | None = None,
    args: Mapping[str, object] | None = None,
    content: str | None = None,
    raw_output: object = None,
    timing: EventTiming | None = None,
    include_null_fields: bool = False,
) -> TrajectoryEvent:
    """Build a ``kind='tool'`` event (``phase='start'`` or ``phase='update'``)."""
    event: TrajectoryEvent = {
        "schema": EVENT_SCHEMA_VERSION,
        "seq": seq,
        "session_id": session_id,
        "source": source,
        "kind": "tool",
        "phase": phase,
        "tool_call_id": tool_call_id,
    }
    optional: tuple[tuple[str, object], ...] = (
        ("title", title),
        ("function_name", function_name),
        ("tool_kind", tool_kind),
        ("status", status),
        ("args", dict(args) if args is not None else None),
        ("content", content),
        ("raw_output", raw_output),
    )
    for key, val in optional:
        if val is not None or include_null_fields:
            event[key] = val
    if timing is not None:
        timing.apply(event)
    return event


def build_permission_event(
    *,
    seq: int,
    source: str,
    session_id: str | None = None,
    outcome: object = None,
    option_id: object = None,
    policy: object = None,
) -> TrajectoryEvent:
    """Build a ``kind='permission'`` event on ``ageval.trajectory.event/1``."""
    return {
        "schema": EVENT_SCHEMA_VERSION,
        "seq": seq,
        "session_id": session_id,
        "source": source,
        "kind": "permission",
        "outcome": outcome,
        "option_id": option_id,
        "policy": policy,
    }


def build_opaque_event(
    *,
    seq: int,
    source: str,
    payload: Mapping[str, object],
    session_id: str | None = None,
    clip_limit: int = DEFAULT_TEXT_CLIP,
) -> TrajectoryEvent:
    """Build a ``kind='opaque'`` event with bounded payload size."""
    return {
        "schema": EVENT_SCHEMA_VERSION,
        "seq": seq,
        "session_id": session_id,
        "source": source,
        "kind": "opaque",
        "payload": clip_payload(payload, limit=clip_limit),
    }


# ---------------------------------------------------------------------------
# Stateless folded turn-row builders (``trajectory.jsonl`` rows)
# ---------------------------------------------------------------------------


def _drop_nulls(row: TurnRow, *, keep: set[str]) -> TurnRow:
    return {k: v for k, v in row.items() if v is not None or k in keep}


def _copy_timing_fields(row: TurnRow, timing: Mapping[str, object] | None) -> None:
    if not timing:
        return
    elapsed = coerce_elapsed_ms(timing.get("elapsed_ms"))
    if elapsed is not None and elapsed > 0:
        row["elapsed_ms"] = elapsed
    started = timing.get("started_at")
    if isinstance(started, str) and started:
        row["started_at"] = started
    ended = timing.get("ended_at")
    if isinstance(ended, str) and ended:
        row["ended_at"] = ended


def build_user_row(
    *,
    content: str,
    turn_index: int,
    session_id: str | None = None,
    source: str = "ageval",
) -> TurnRow:
    return {
        "type": "turn",
        "role": "user",
        "content": content,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": source,
    }


def build_thought_row(
    *,
    content: str,
    turn_index: int,
    session_id: str | None = None,
    source: str = "ageval",
    timing: Mapping[str, object] | None = None,
) -> TurnRow:
    row: TurnRow = {
        "type": "turn",
        "role": "assistant",
        "part": "thought",
        "content": content,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": source,
    }
    _copy_timing_fields(row, timing)
    return _drop_nulls(row, keep={"type", "role", "turn_index", "source"})


def build_assistant_row(
    *,
    content: str,
    turn_index: int,
    session_id: str | None = None,
    source: str = "ageval",
    timing: Mapping[str, object] | None = None,
) -> TurnRow:
    row: TurnRow = {
        "type": "turn",
        "role": "assistant",
        "content": content,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": source,
    }
    _copy_timing_fields(row, timing)
    return _drop_nulls(row, keep={"type", "role", "turn_index", "source"})


def build_tool_call_row(
    *,
    tool_call_id: str,
    function_name: str,
    turn_index: int,
    source: str,
    session_id: str | None = None,
    title: str | None = None,
    kind: str | None = None,
    status: str | None = None,
    args: Mapping[str, object] | None = None,
    timing: Mapping[str, object] | None = None,
) -> TurnRow:
    row: TurnRow = {
        "type": "tool_call",
        "tool_call_id": tool_call_id,
        "title": title,
        "function_name": function_name or "tool",
        "kind": kind,
        "status": status,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": source,
    }
    if args is not None:
        row["args"] = dict(args)
    _copy_timing_fields(row, timing)
    return _drop_nulls(row, keep={"type", "tool_call_id", "turn_index", "source"})


def build_observation_row(
    *,
    tool_call_id: str,
    turn_index: int,
    source: str,
    session_id: str | None = None,
    status: str | None = None,
    content: str | None = None,
    raw_output: object = None,
    timing: Mapping[str, object] | None = None,
) -> TurnRow:
    row: TurnRow = {
        "type": "observation",
        "tool_call_id": tool_call_id,
        "status": status,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": source,
    }
    if content is not None:
        row["content"] = content
    if raw_output is not None:
        row["raw_output"] = raw_output
    _copy_timing_fields(row, timing)
    return _drop_nulls(row, keep={"type", "tool_call_id", "turn_index", "source"})


def build_terminal_row(
    *,
    ok: bool,
    error: str | None,
    turn_index: int,
    session_id: str | None = None,
    structured: Mapping[str, object] | None = None,
    usage: Mapping[str, object] | None = None,
    extra: Mapping[str, object] | None = None,
    metadata: Mapping[str, object] | None = None,
    source: str = "ageval",
) -> TurnRow:
    meta_out: TurnRow = dict(metadata) if isinstance(metadata, Mapping) else {}
    terminal: TurnRow = {
        "type": "terminal",
        "ok": ok,
        "error": error,
        "turn_index": turn_index,
        "session_id": session_id,
        "structured": dict(structured) if structured is not None else None,
        "usage": dict(usage) if usage is not None else None,
        "stop_reason": meta_out.get("stop_reason") if meta_out else None,
        "metadata": meta_out,
        "source": source,
    }
    if isinstance(extra, Mapping) and extra:
        terminal["extra"] = dict(extra)
    if terminal.get("elapsed_ms") is None and meta_out:
        elapsed = coerce_elapsed_ms(meta_out.get("elapsed_ms"))
        if elapsed is None:
            elapsed = coerce_elapsed_ms(meta_out.get("latency_ms"))
        if elapsed is not None:
            terminal["elapsed_ms"] = elapsed
    return terminal


# ---------------------------------------------------------------------------
# Stateful event stream builder
# ---------------------------------------------------------------------------


class TrajectoryEventBuilder:
    """Accumulates monotonic ``ageval.trajectory.event/1`` events for one mapper."""

    def __init__(
        self,
        *,
        source: str,
        session_id: str | None = None,
        track_spans: bool = False,
    ) -> None:
        self.source = source
        self.session_id = session_id
        self.track_spans = track_spans
        self.events: list[TrajectoryEvent] = []
        self._seq = 0
        self._tool_starts: dict[str, str] = {}
        self._tool_names: dict[str, str] = {}

    @property
    def seq(self) -> int:
        return self._seq

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _sid(self, session_id: str | None) -> str | None:
        return self.session_id if session_id is None else session_id

    def remember_tool_start(self, tool_call_id: str, timestamp: str | None) -> None:
        """Record the first observed start timestamp for *tool_call_id*."""
        if (
            isinstance(timestamp, str)
            and timestamp.strip()
            and tool_call_id not in self._tool_starts
        ):
            self._tool_starts[tool_call_id] = timestamp.strip()

    def tool_start_at(self, tool_call_id: str) -> str | None:
        return self._tool_starts.get(tool_call_id)

    def tool_name(self, tool_call_id: str, default: str = "tool") -> str:
        return self._tool_names.get(tool_call_id, default)

    def adopt(self, event: Mapping[str, object]) -> TrajectoryEvent:
        """Copy an already-schema-conformant event, stamping source & next seq."""
        row = dict(event)
        row["schema"] = EVENT_SCHEMA_VERSION
        row["source"] = self.source
        row["seq"] = self.next_seq()
        self.events.append(row)
        return row

    def text(
        self,
        channel: TextChannel,
        text: str,
        *,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        clip: int | None = None,
    ) -> TrajectoryEvent:
        row = build_text_event(
            seq=self.next_seq(),
            source=self.source,
            channel=channel,
            text=text,
            session_id=self._sid(session_id),
            timing=timing,
            clip=clip,
        )
        self.events.append(row)
        return row

    def user(
        self,
        text: str,
        *,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        clip: int | None = None,
    ) -> TrajectoryEvent:
        return self.text("user", text, session_id=session_id, timing=timing, clip=clip)

    def thought(
        self,
        text: str,
        *,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        clip: int | None = None,
    ) -> TrajectoryEvent:
        return self.text("thought", text, session_id=session_id, timing=timing, clip=clip)

    def assistant(
        self,
        text: str,
        *,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        clip: int | None = None,
    ) -> TrajectoryEvent:
        return self.text("assistant", text, session_id=session_id, timing=timing, clip=clip)

    def tool_call(
        self,
        tool_call_id: str | None = None,
        *,
        function_name: str | None = None,
        title: str | None = None,
        tool_kind: str | None = None,
        status: str | None = "pending",
        args: Mapping[str, object] | None = None,
        content: str | None = None,
        raw_output: object = None,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        id_prefix: str | None = None,
        include_null_fields: bool = False,
    ) -> TrajectoryEvent:
        seq = self.next_seq()
        cid = (
            tool_call_id.strip()
            if isinstance(tool_call_id, str) and tool_call_id.strip()
            else f"{id_prefix or self.source}_{seq}"
        )
        if isinstance(function_name, str) and function_name:
            self._tool_names[cid] = function_name
        row = build_tool_event(
            seq=seq,
            source=self.source,
            phase="start",
            tool_call_id=cid,
            session_id=self._sid(session_id),
            title=title,
            function_name=function_name,
            tool_kind=tool_kind,
            status=status,
            args=args,
            content=content,
            raw_output=raw_output,
            timing=timing,
            include_null_fields=include_null_fields,
        )
        if self.track_spans:
            start_iso = row.get("started_at") or row.get("at")
            if isinstance(start_iso, str) and start_iso:
                self.remember_tool_start(cid, start_iso)
                row.setdefault("started_at", start_iso)
        self.events.append(row)
        return row

    def observation(
        self,
        tool_call_id: str | None = None,
        *,
        function_name: str | None = None,
        title: str | None = None,
        tool_kind: str | None = None,
        status: str | None = "completed",
        content: str | None = None,
        raw_output: object = None,
        args: Mapping[str, object] | None = None,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        derive_span: bool | None = None,
        id_prefix: str | None = None,
        include_null_fields: bool = False,
    ) -> TrajectoryEvent:
        seq = self.next_seq()
        cid = (
            tool_call_id.strip()
            if isinstance(tool_call_id, str) and tool_call_id.strip()
            else f"{id_prefix or self.source}_{seq}"
        )
        row = build_tool_event(
            seq=seq,
            source=self.source,
            phase="update",
            tool_call_id=cid,
            session_id=self._sid(session_id),
            title=title,
            function_name=function_name,
            tool_kind=tool_kind,
            status=status,
            args=args,
            content=content,
            raw_output=raw_output,
            timing=timing,
            include_null_fields=include_null_fields,
        )
        should_derive = self.track_spans if derive_span is None else derive_span
        if should_derive:
            self.apply_tool_span(row, cid)
        self.events.append(row)
        return row

    def apply_tool_span(self, row: TrajectoryEvent, tool_call_id: str) -> None:
        """Backfill ``started_at``, ``ended_at``, and derived ``elapsed_ms`` on a tool update."""
        start_iso = self._tool_starts.get(tool_call_id)
        if not start_iso and isinstance(row.get("started_at"), str):
            start_iso = row["started_at"]
        if start_iso:
            row["started_at"] = start_iso
            self._tool_starts.setdefault(tool_call_id, start_iso)
        end_iso = row.get("ended_at") if isinstance(row.get("ended_at"), str) else None
        if not end_iso and isinstance(row.get("at"), str):
            end_iso = row["at"]
        if end_iso:
            row["ended_at"] = end_iso
        if row.get("elapsed_ms") is None and start_iso and end_iso:
            elapsed = iso_delta_ms(start_iso, end_iso)
            if elapsed is not None and elapsed > 0:
                row["elapsed_ms"] = elapsed

    def permission(
        self,
        *,
        outcome: object = None,
        option_id: object = None,
        policy: object = None,
        session_id: str | None = None,
    ) -> TrajectoryEvent:
        row = build_permission_event(
            seq=self.next_seq(),
            source=self.source,
            session_id=self._sid(session_id),
            outcome=outcome,
            option_id=option_id,
            policy=policy,
        )
        self.events.append(row)
        return row

    def opaque(
        self,
        payload: Mapping[str, object],
        *,
        session_id: str | None = None,
        clip_limit: int = DEFAULT_TEXT_CLIP,
    ) -> TrajectoryEvent:
        row = build_opaque_event(
            seq=self.next_seq(),
            source=self.source,
            payload=payload,
            session_id=self._sid(session_id),
            clip_limit=clip_limit,
        )
        self.events.append(row)
        return row


__all__ = [
    "DEFAULT_TEXT_CLIP",
    "EVENT_SCHEMA_VERSION",
    "EventTiming",
    "TextChannel",
    "ToolPhase",
    "TrajectoryEvent",
    "TrajectoryEventBuilder",
    "TurnRow",
    "build_assistant_row",
    "build_observation_row",
    "build_opaque_event",
    "build_permission_event",
    "build_terminal_row",
    "build_text_event",
    "build_thought_row",
    "build_tool_call_row",
    "build_tool_event",
    "build_user_row",
    "clip_payload",
    "clip_text",
    "coerce_elapsed_ms",
    "coerce_event_at",
    "coerce_iso",
    "delta_epoch_ms",
    "epoch_to_iso",
    "extract_timing",
    "first_elapsed_ms",
    "format_iso",
    "infer_tool_kind",
    "iso_delta_ms",
    "normalize_usage",
    "parse_iso",
    "parse_tool_args",
    "stringify_value",
    "sum_usage",
    "utc_now_iso",
]
