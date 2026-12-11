"""Strongly typed trajectory event builder & normalization primitives.

Pure Python stdlib module (zero ``ageval`` imports) so it can be imported on
the host via ``ageval.evidence.trajectory`` or uploaded standalone into box
worker environments without installing ``ageval`` Core.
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

_ELAPSED_KEYS: Final[tuple[str, ...]] = ("elapsed_ms", "elapsedMs", "duration_ms", "durationMs")
_STARTED_KEYS: Final[tuple[str, ...]] = ("started_at", "startedAt")
_ENDED_KEYS: Final[tuple[str, ...]] = ("ended_at", "endedAt")
_AT_KEYS: Final[tuple[str, ...]] = ("timestamp", "created_at", "started_at", "at")
_VENDOR_AT_KEYS: Final[tuple[str, ...]] = ("timestamp", "created_at", "started_at")


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _strip(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


# ---------------------------------------------------------------------------
# Timestamp & elapsed_ms normalization
# ---------------------------------------------------------------------------


def parse_iso(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp string into an aware UTC ``datetime``."""
    text = _strip(value)
    if text is None:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed).astimezone(UTC)


def format_iso(value: datetime) -> str:
    """Format an aware ``datetime`` as canonical UTC ISO-8601 with ``Z``."""
    utc = value.astimezone(UTC)
    stamp = utc.strftime("%Y-%m-%dT%H:%M:%S")
    if utc.microsecond:
        stamp = f"{stamp}.{utc.microsecond:06d}".rstrip("0")
    return stamp + "Z"


def utc_now_iso() -> str:
    return format_iso(datetime.now(UTC))


def coerce_iso(value: object) -> str | None:
    parsed = parse_iso(value)
    return format_iso(parsed) if parsed is not None else None


def epoch_to_iso(value: object) -> str | None:
    """Convert an epoch timestamp (seconds or milliseconds) to canonical UTC ISO."""
    ms = _finite(value)
    if ms is None or ms <= 0:
        return None
    if ms < 1e11:
        ms *= 1000.0
    try:
        return format_iso(datetime.fromtimestamp(ms / 1000.0, tz=UTC))
    except (OverflowError, OSError, ValueError):
        return None


def coerce_elapsed_ms(value: object) -> float | None:
    """Validate a finite non-negative millisecond duration, rejecting ``bool``."""
    num = _finite(value)
    return num if num is not None and num >= 0 else None


def iso_delta_ms(started: object, ended: object) -> float | None:
    """Compute elapsed milliseconds between two ISO timestamps (clamped >= 0)."""
    a, b = parse_iso(started), parse_iso(ended)
    if a is None or b is None:
        return None
    delta = (b - a).total_seconds() * 1000.0
    return 0.0 if delta < 0 else round(delta, 3)


def delta_epoch_ms(start: float | None, end: object) -> float | None:
    """Compute positive elapsed milliseconds between two numeric epoch ms values."""
    end_f = _finite(end)
    if start is None or end_f is None:
        return None
    delta = end_f - float(start)
    return round(delta, 3) if delta > 0 else None


def _first_str(sources: Sequence[object], keys: tuple[str, ...]) -> str | None:
    for src in sources:
        if isinstance(src, Mapping):
            for key in keys:
                if (val := _strip(src.get(key))) is not None:
                    return val
    return None


def first_elapsed_ms(*sources: object) -> float | None:
    """Return the first valid elapsed/duration ms value across *sources*."""
    for src in sources:
        if isinstance(src, Mapping):
            for key in _ELAPSED_KEYS:
                if (elapsed := coerce_elapsed_ms(src.get(key))) is not None:
                    return elapsed
    return None


def coerce_event_at(*sources: object, prefer_epoch: bool = False) -> str | None:
    """Extract an event timestamp across *sources* (vendor clock before receive ``at``)."""
    if not prefer_epoch:
        return _first_str(sources, _AT_KEYS)
    epoch_iso: str | None = None
    receive: str | None = None
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        if (vendor := _first_str((src,), _VENDOR_AT_KEYS)) is not None:
            return vendor
        if epoch_iso is None:
            epoch_iso = epoch_to_iso(src.get("time"))
        if receive is None:
            receive = _strip(src.get("at"))
    return epoch_iso or receive


@dataclass(frozen=True, slots=True)
class EventTiming:
    """Normalized timing metadata attachable to any trajectory event."""

    at: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    elapsed_ms: float | None = None

    def apply(self, target: TrajectoryEvent) -> None:
        for key, raw in (
            ("at", self.at),
            ("started_at", self.started_at),
            ("ended_at", self.ended_at),
        ):
            if (val := _strip(raw)) is not None:
                target[key] = val
        if (elapsed := coerce_elapsed_ms(self.elapsed_ms)) is not None:
            target["elapsed_ms"] = elapsed


def extract_timing(
    *sources: object,
    at_sources: Sequence[object] | None = None,
    prefer_epoch: bool = False,
    last_ended: bool = False,
) -> EventTiming:
    """Extract normalized ``EventTiming`` from one or more vendor dicts."""
    at = (
        _first_str(at_sources, ("at",))
        if at_sources is not None
        else coerce_event_at(*sources, prefer_epoch=prefer_epoch)
    )
    ended_pool = tuple(reversed(sources)) if last_ended else sources
    return EventTiming(
        at=at,
        started_at=_first_str(sources, _STARTED_KEYS),
        ended_at=_first_str(ended_pool, _ENDED_KEYS),
        elapsed_ms=first_elapsed_ms(*sources),
    )


# ---------------------------------------------------------------------------
# Usage, argument, tool-kind & payload normalization
# ---------------------------------------------------------------------------


def _first_int(raw: Mapping[str, object], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if (num := _finite(raw.get(key))) is not None:
            return int(num)
    return None


def normalize_usage(raw: Mapping[str, object]) -> dict[str, int]:
    """Normalize snake_case / camelCase token counters into canonical keys."""
    out: dict[str, int] = {}
    for dest, aliases in (
        ("input_tokens", ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens")),
        (
            "output_tokens",
            ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
        ),
        ("cache_read_tokens", ("cache_read_tokens", "cacheReadTokens", "cached_tokens")),
        ("reasoning_tokens", ("reasoning_tokens", "reasoningTokens")),
    ):
        if (val := _first_int(raw, aliases)) is not None:
            out[dest] = val
    if "input_tokens" in out or "output_tokens" in out:
        out["total_tokens"] = out.get("input_tokens", 0) + out.get("output_tokens", 0)
    return out


def sum_usage(usages: Sequence[Mapping[str, object]]) -> dict[str, int] | None:
    """Sum normalized per-step usage dicts; returns ``None`` when none present."""
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "reasoning_tokens": 0}
    seen = False
    for raw in usages:
        if not (part := normalize_usage(raw)):
            continue
        seen = True
        for key in totals:
            if isinstance(val := part.get(key), int):
                totals[key] += val
    if not seen:
        return None
    out = {k: v for k, v in totals.items() if v or k in {"input_tokens", "output_tokens"}}
    out["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    return out


def parse_tool_args(value: object, *, fallback_key: str | None = None) -> dict[str, object]:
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
    for kind, tokens in (
        ("execute", ("bash", "shell", "exec", "python")),
        ("read", ("read", "cat", "view")),
        ("edit", ("write", "edit", "str_replace")),
    ):
        if any(token in lowered for token in tokens):
            return kind
    return "other"


def clip_text(text: str, *, limit: int | None = DEFAULT_TEXT_CLIP, tail: bool = False) -> str:
    """Bound text length to *limit* characters (prefix by default, or suffix if *tail*)."""
    if limit is None or limit <= 0 or len(text) <= limit:
        return text
    return text[-limit:] if tail else text[:limit]


def clip_payload(raw: Mapping[str, object], *, limit: int = DEFAULT_TEXT_CLIP) -> dict[str, object]:
    """Bound serialized size of an opaque vendor payload dict."""
    try:
        blob = json.dumps(raw, ensure_ascii=False, default=str)
    except TypeError:
        return {"repr": str(raw)[:limit]}
    return dict(raw) if len(blob) <= limit else {"clipped": True, "preview": blob[:limit]}


def stringify_value(value: object) -> str:
    """Serialize *value* as string (JSON for containers, str fallback)."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError:
        return str(value)


# ---------------------------------------------------------------------------
# Stateful event stream builder
# ---------------------------------------------------------------------------


class TrajectoryEventBuilder:
    """Accumulates monotonic ``ageval.trajectory.event/1`` events for one mapper."""

    def __init__(
        self, *, source: str, session_id: str | None = None, track_spans: bool = False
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

    def _base(self, kind: str, session_id: str | None, **fields: object) -> TrajectoryEvent:
        return {
            "schema": EVENT_SCHEMA_VERSION,
            "seq": self.next_seq(),
            "session_id": self.session_id if session_id is None else session_id,
            "source": self.source,
            "kind": kind,
            **fields,
        }

    def remember_tool_start(self, tool_call_id: str, timestamp: str | None) -> None:
        if (ts := _strip(timestamp)) is not None and tool_call_id not in self._tool_starts:
            self._tool_starts[tool_call_id] = ts

    def tool_start_at(self, tool_call_id: str) -> str | None:
        return self._tool_starts.get(tool_call_id)

    def tool_name(self, tool_call_id: str, default: str = "tool") -> str:
        return self._tool_names.get(tool_call_id, default)

    def adopt(self, event: Mapping[str, object]) -> TrajectoryEvent:
        """Copy an already-schema-conformant event, stamping source & next seq."""
        row = {
            **dict(event),
            "schema": EVENT_SCHEMA_VERSION,
            "source": self.source,
            "seq": self.next_seq(),
        }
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
        row = self._base("text", session_id, channel=channel, text=clip_text(text, limit=clip))
        if timing is not None:
            timing.apply(row)
        self.events.append(row)
        return row

    def user(self, text: str, **kw: Any) -> TrajectoryEvent:
        return self.text("user", text, **kw)

    def thought(self, text: str, **kw: Any) -> TrajectoryEvent:
        return self.text("thought", text, **kw)

    def assistant(self, text: str, **kw: Any) -> TrajectoryEvent:
        return self.text("assistant", text, **kw)

    def _emit_tool(
        self,
        phase: ToolPhase,
        tool_call_id: str | None,
        *,
        function_name: str | None = None,
        title: str | None = None,
        tool_kind: str | None = None,
        status: str | None = None,
        args: Mapping[str, object] | None = None,
        content: str | None = None,
        raw_output: object = None,
        session_id: str | None = None,
        timing: EventTiming | None = None,
        id_prefix: str | None = None,
        include_null_fields: bool = False,
    ) -> tuple[TrajectoryEvent, str]:
        row = self._base("tool", session_id, phase=phase, tool_call_id="")
        cid = _strip(tool_call_id) or f"{id_prefix or self.source}_{row['seq']}"
        row["tool_call_id"] = cid
        for key, val in (
            ("title", title),
            ("function_name", function_name),
            ("tool_kind", tool_kind),
            ("status", status),
            ("args", dict(args) if args is not None else None),
            ("content", content),
            ("raw_output", raw_output),
        ):
            if val is not None or include_null_fields:
                row[key] = val
        if timing is not None:
            timing.apply(row)
        return row, cid

    def tool_call(
        self,
        tool_call_id: str | None = None,
        *,
        function_name: str | None = None,
        status: str | None = "pending",
        **kw: Any,
    ) -> TrajectoryEvent:
        row, cid = self._emit_tool(
            "start", tool_call_id, function_name=function_name, status=status, **kw
        )
        if isinstance(function_name, str) and function_name:
            self._tool_names[cid] = function_name
        if (
            self.track_spans
            and isinstance(start_iso := row.get("started_at") or row.get("at"), str)
            and start_iso
        ):
            self.remember_tool_start(cid, start_iso)
            row.setdefault("started_at", start_iso)
        self.events.append(row)
        return row

    def observation(
        self,
        tool_call_id: str | None = None,
        *,
        status: str | None = "completed",
        derive_span: bool | None = None,
        **kw: Any,
    ) -> TrajectoryEvent:
        row, cid = self._emit_tool("update", tool_call_id, status=status, **kw)
        if self.track_spans if derive_span is None else derive_span:
            self.apply_tool_span(row, cid)
        self.events.append(row)
        return row

    def apply_tool_span(self, row: TrajectoryEvent, tool_call_id: str) -> None:
        """Backfill ``started_at``, ``ended_at``, and derived ``elapsed_ms`` on a tool update."""
        start_iso = self._tool_starts.get(tool_call_id) or (
            row["started_at"] if isinstance(row.get("started_at"), str) else None
        )
        if start_iso:
            row["started_at"] = start_iso
            self._tool_starts.setdefault(tool_call_id, start_iso)
        end_iso = (
            row["ended_at"]
            if isinstance(row.get("ended_at"), str)
            else (row["at"] if isinstance(row.get("at"), str) else None)
        )
        if end_iso:
            row["ended_at"] = end_iso
        if (
            row.get("elapsed_ms") is None
            and start_iso
            and end_iso
            and (elapsed := iso_delta_ms(start_iso, end_iso)) is not None
            and elapsed > 0
        ):
            row["elapsed_ms"] = elapsed

    def permission(
        self,
        *,
        outcome: object = None,
        option_id: object = None,
        policy: object = None,
        session_id: str | None = None,
    ) -> TrajectoryEvent:
        row = self._base(
            "permission", session_id, outcome=outcome, option_id=option_id, policy=policy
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
        row = self._base("opaque", session_id, payload=clip_payload(payload, limit=clip_limit))
        self.events.append(row)
        return row
