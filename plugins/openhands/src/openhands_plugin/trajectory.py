"""Map an OpenHands trajectory file to ``ageval.trajectory.event/1``.

The worker writes ``openhands.trajectory/1`` steps. This module does not
import the OpenHands SDK and does not emit ACP ``session_update`` rows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ageval.evidence.trajectory import (
    DEFAULT_TEXT_CLIP,
    EVENT_SCHEMA_VERSION,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    clip_text,
    parse_tool_args,
)

SCHEMA = EVENT_SCHEMA_VERSION
TRAJECTORY_SCHEMA = "openhands.trajectory/1"
_SOURCE = "openhands"


def _call_id(raw: Mapping[str, object]) -> str | None:
    found = raw.get("tool_call_id")
    if isinstance(found, str) and found.strip():
        return found.strip()
    return None


def to_ageval_trajectory_events(
    steps: Sequence[Mapping[str, object]],
    *,
    session_id: str = "openhands",
) -> list[TrajectoryEvent]:
    """Translate worker steps into the Core trajectory contract."""
    builder = TrajectoryEventBuilder(source=_SOURCE, session_id=session_id)
    for raw in steps:
        if not isinstance(raw, Mapping):
            continue
        kind = str(raw.get("type") or "")
        if kind == "user_message":
            builder.user(str(raw.get("content") or ""), clip=DEFAULT_TEXT_CLIP)
            continue
        if kind == "thought":
            text = str(raw.get("content") or "").strip()
            if text:
                builder.thought(text, clip=DEFAULT_TEXT_CLIP)
            continue
        if kind == "assistant_message":
            text = str(raw.get("content") or "").strip()
            if text:
                builder.assistant(text, clip=DEFAULT_TEXT_CLIP)
            continue
        if kind == "tool_call":
            name = str(raw.get("name") or "tool")
            builder.tool_call(
                _call_id(raw),
                function_name=name,
                title=name,
                args=parse_tool_args(raw.get("arguments"), fallback_key="value"),
                status="pending",
            )
            continue
        if kind == "tool_result":
            name = str(raw.get("name") or "tool")
            builder.observation(
                _call_id(raw),
                function_name=name,
                title=name,
                content=clip_text(str(raw.get("content") or ""), limit=DEFAULT_TEXT_CLIP),
                status="completed",
            )
    return builder.events


__all__ = ["SCHEMA", "TRAJECTORY_SCHEMA", "to_ageval_trajectory_events"]
