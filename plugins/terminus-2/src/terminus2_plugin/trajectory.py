"""Map one terminus-2 episode onto ``ageval.trajectory.event/1``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ageval.evidence.trajectory import (
    DEFAULT_TEXT_CLIP,
    EVENT_SCHEMA_VERSION,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    clip_text,
)
from terminus2_plugin import PLUGIN_ID

SCHEMA = EVENT_SCHEMA_VERSION


def episode_events(
    records: Sequence[Mapping[str, object]],
    *,
    session_id: str,
) -> list[TrajectoryEvent]:
    """Tool start/update rows for each keystroke batch, plus analysis as thought."""
    builder = TrajectoryEventBuilder(source=PLUGIN_ID, session_id=session_id)
    for record in records:
        analysis = str(record.get("analysis") or "").strip()
        if analysis:
            builder.thought(analysis, clip=DEFAULT_TEXT_CLIP)
        if "keystrokes" not in record:
            continue
        keystrokes = str(record.get("keystrokes") or "")
        stored = record.get("tool_call_id")
        stored_id = stored if isinstance(stored, str) and stored else None
        start = builder.tool_call(
            stored_id,
            function_name="tmux",
            title="tmux",
            args={"keystrokes": keystrokes[:4000], "duration": record.get("duration")},
            status="pending",
            id_prefix="terminus2",
        )
        completed = bool(record.get("completed", True))
        builder.observation(
            str(start["tool_call_id"]),
            function_name="tmux",
            title="tmux",
            content=clip_text(str(record.get("screen") or ""), limit=DEFAULT_TEXT_CLIP),
            status="completed" if completed else "failed",
        )
    return builder.events


__all__ = ["SCHEMA", "episode_events"]
