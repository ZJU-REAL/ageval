"""Map wrapper-emitted ACP events to ``ageval.trajectory.event/1``.

Vendor CLI logs are never scraped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from ageval.evidence.trajectory import (
    EVENT_SCHEMA_VERSION,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    extract_timing,
)

SCHEMA = EVENT_SCHEMA_VERSION
_SOURCE = "acp-oneshot"


def to_ageval_trajectory_events(
    raw_events: Sequence[Mapping[str, object]],
    *,
    session_id: str = "acp-oneshot",
) -> list[TrajectoryEvent]:
    """Wrapper events → Core-owned trajectory rows with this plugin as source."""
    builder = TrajectoryEventBuilder(source=_SOURCE, session_id=session_id)

    for raw in raw_events:
        if not isinstance(raw, Mapping):
            continue
        if raw.get("schema") == SCHEMA:
            builder.adopt(raw)
            continue

        raw_sid = raw.get("session_id")
        sid = raw_sid if isinstance(raw_sid, str) else session_id
        if raw.get("type") == "permission_decision":
            builder.permission(
                session_id=sid,
                outcome=raw.get("outcome"),
                option_id=raw.get("option_id"),
                policy=raw.get("policy"),
            )
            continue

        channel = raw.get("channel")
        text = raw.get("text")
        if channel in {"thought", "assistant"} and isinstance(text, str):
            text_channel: Literal["thought", "assistant"] = (
                "thought" if channel == "thought" else "assistant"
            )
            builder.text(
                text_channel,
                text,
                session_id=sid,
                timing=extract_timing(raw, at_sources=(raw,)),
            )

        raw_upd = raw.get("update")
        upd: Mapping[str, object] = raw_upd if isinstance(raw_upd, Mapping) else {}
        session_upd = (
            upd.get("sessionUpdate") or upd.get("session_update") or raw.get("session_update")
        )
        if session_upd not in {"tool_call", "tool_call_update"}:
            continue
        call_id = upd.get("toolCallId") or upd.get("tool_call_id") or raw.get("tool_call_id")
        if not call_id:
            continue
        title = upd.get("title") or raw.get("title")
        status = upd.get("status") or raw.get("status")
        emit = builder.tool_call if session_upd == "tool_call" else builder.observation
        emit(
            str(call_id),
            session_id=sid,
            title=str(title) if title is not None else None,
            status=str(status) if status is not None else None,
            timing=extract_timing(upd, raw, at_sources=(raw,)),
        )
    return builder.events
