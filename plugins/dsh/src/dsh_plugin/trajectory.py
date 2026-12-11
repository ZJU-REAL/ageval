"""Map DeepSeek Harness session events to ``ageval.trajectory.event/1``.

Vendor-native rows stay in ``backend_raw/``. This module never emits ACP
``session_update`` shapes. Imports only the pure-stdlib
``ageval.evidence.trajectory_events`` builder so it runs identically on host
and inside uploaded container boxes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ageval.evidence.trajectory_events import (
    EVENT_SCHEMA_VERSION,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    coerce_event_at,
    delta_epoch_ms,
    extract_timing,
    infer_tool_kind,
    parse_tool_args,
    sum_usage,
)

SCHEMA = EVENT_SCHEMA_VERSION
_SOURCE = "dsh"

# Streaming / bookkeeping — dump as vendor raw, do not fold token deltas.
_SKIP_TYPES = frozenset(
    {
        "assistant/chunk",
        "reasoning-chunks",
        "text-chunks",
        "tool-call-chunks",
        "request/header",
        "request/context",
        "session/title",
        "session",
        "agent/inbox/spliced",
        "turn/start",
        "step/start",
        "step/end",
        "user/message",
    }
)


def to_ageval_trajectory_events(
    raw_events: Sequence[Mapping[str, object]],
    *,
    session_id: str = "dsh",
) -> list[TrajectoryEvent]:
    """Committed DSH session events → Core-owned trajectory events."""
    builder = TrajectoryEventBuilder(source=_SOURCE, session_id=session_id, track_spans=True)
    step_started_ms: float | None = None

    for raw in raw_events:
        if not isinstance(raw, Mapping):
            continue
        event = _unwrap_event(raw)
        et = str(event.get("type") or "")
        if et == "step/start":
            raw_t = event.get("time")
            if raw_t is None:
                raw_t = raw.get("time")
            if isinstance(raw_t, int | float) and not isinstance(raw_t, bool):
                step_started_ms = float(raw_t)
            continue
        if et in _SKIP_TYPES or et == "turn/end":
            continue
        raw_data = event.get("data")
        data: Mapping[str, object] = raw_data if isinstance(raw_data, Mapping) else {}
        if et == "assistant/message":
            llm_ms = delta_epoch_ms(step_started_ms, event.get("time", raw.get("time")))
            _emit_assistant_message(builder, data, elapsed_ms=llm_ms, event=event, raw=raw)
        elif et == "tool/call":
            raw_cid = data.get("callId") or data.get("id")
            call_id = str(raw_cid) if raw_cid else None
            name = str(data.get("name") or "tool")
            timing = extract_timing(event, data, raw, prefer_epoch=True, last_ended=True)
            builder.tool_call(
                call_id,
                title=name,
                function_name=name,
                tool_kind=infer_tool_kind(name),
                status="pending",
                args=parse_tool_args(data.get("arguments"), fallback_key="raw"),
                timing=timing,
                id_prefix="dsh_tool",
            )
        elif et == "tool/result":
            call_id, content, is_error = _parse_tool_result(data)
            name = builder.tool_name(call_id, "tool")
            timing = extract_timing(event, data, raw, prefer_epoch=True, last_ended=True)
            builder.observation(
                call_id or None,
                title=name,
                function_name=name,
                tool_kind="other",
                status="failed" if is_error else "completed",
                content=content,
                timing=timing,
                id_prefix="dsh_tool",
            )
        else:
            builder.opaque(event)
    return builder.events


def extract_usage(
    raw_events: Sequence[Mapping[str, object]],
) -> dict[str, int] | None:
    """Sum per-step committed usage for one Session.run interval.

    DSH emits usage on every ``assistant/message`` (and a matching
    ``assistant/chunk``). Chunks are ignored so a message+chunk pair is not
    double-counted. Not ACP UsageUpdate.
    """
    usages: list[Mapping[str, object]] = []
    for raw in raw_events:
        if not isinstance(raw, Mapping):
            continue
        event = _unwrap_event(raw)
        if event.get("type") != "assistant/message":
            continue
        data = event.get("data")
        if not isinstance(data, Mapping):
            continue
        usage = data.get("usage")
        if isinstance(usage, Mapping):
            usages.append(usage)
    return sum_usage(usages)


def extract_finish_reason(
    raw_events: Sequence[Mapping[str, object]],
) -> str | None:
    for raw in reversed(tuple(raw_events)):
        if not isinstance(raw, Mapping):
            continue
        event = _unwrap_event(raw)
        if event.get("type") != "turn/end":
            continue
        data = event.get("data")
        if not isinstance(data, Mapping):
            continue
        reason = data.get("reason")
        if not isinstance(reason, Mapping):
            continue
        kind = reason.get("kind")
        if isinstance(kind, str) and kind:
            return kind
    return None


def _emit_assistant_message(
    builder: TrajectoryEventBuilder,
    data: Mapping[str, object],
    *,
    elapsed_ms: float | None = None,
    event: Mapping[str, object] | None = None,
    raw: Mapping[str, object] | None = None,
) -> None:
    raw_msg = data.get("message")
    message: Mapping[str, object] = raw_msg if isinstance(raw_msg, Mapping) else data
    content = message.get("content")
    if not isinstance(content, list):
        return
    emitted: list[TrajectoryEvent] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        btype = str(block.get("type") or "")
        if btype == "reasoning":
            text = str(block.get("text") or "")
            if text:
                emitted.append(builder.thought(text))
        elif btype == "text":
            text = str(block.get("text") or "")
            if text:
                emitted.append(builder.assistant(text))
        elif btype == "tool-call":
            # Committed tool-call on the message — tool/call event is the source
            # of truth; skip the duplicate block.
            continue
    # Stamp the visible reply (assistant text) when present. Reasoning-only
    # steps keep the duration on thought. Never leave the final agent bubble
    # empty because the time went to a hidden thought fold.
    stamp = next((row for row in reversed(emitted) if row.get("channel") == "assistant"), None)
    if stamp is None and emitted:
        stamp = emitted[-1]
    if stamp is not None:
        if elapsed_ms is not None and elapsed_ms > 0:
            stamp["elapsed_ms"] = float(elapsed_ms)
        sources = tuple(x for x in (event, raw) if x is not None)
        if sources:
            at = coerce_event_at(*sources, prefer_epoch=True)
            if at:
                stamp["at"] = at
                stamp["ended_at"] = at


def _parse_tool_result(data: Mapping[str, object]) -> tuple[str, str, bool]:
    raw_msg = data.get("message")
    message: Mapping[str, object] = raw_msg if isinstance(raw_msg, Mapping) else {}
    raw_src = message.get("source")
    source: Mapping[str, object] = raw_src if isinstance(raw_src, Mapping) else {}
    call_id = str(source.get("callId") or "")
    parts: list[str] = []
    is_error = False
    content = message.get("content")
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, Mapping):
                continue
            if not call_id:
                call_id = str(item.get("toolCallId") or "")
            if item.get("isError"):
                is_error = True
            inner = item.get("content")
            if isinstance(inner, list):
                for block in inner:
                    if isinstance(block, Mapping) and block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
            elif isinstance(inner, str):
                parts.append(inner)
    return call_id, "".join(parts), is_error


def _unwrap_event(raw: Mapping[str, object]) -> Mapping[str, object]:
    inner = raw.get("event")
    if isinstance(inner, Mapping) and ("type" in inner or "data" in inner):
        return inner
    return raw
