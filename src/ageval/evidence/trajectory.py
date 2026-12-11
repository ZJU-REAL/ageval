"""Core trajectory writer — consumes ``ageval.trajectory.event/1`` only.

Adapters map vendor-native streams into the neutral event contract via
``TrajectoryEventBuilder``; this module folds those events into turn rows and
the engine writes the Attempt's ``trajectory.jsonl`` from them. Observational —
never PASS.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from ageval.evidence.schema import EVENT_SCHEMA_VERSION
from ageval.evidence.trajectory_events import (
    DEFAULT_TEXT_CLIP,
    EventTiming,
    TextChannel,
    ToolPhase,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    TurnRow,
    build_assistant_row,
    build_observation_row,
    build_opaque_event,
    build_permission_event,
    build_terminal_row,
    build_text_event,
    build_thought_row,
    build_tool_call_row,
    build_tool_event,
    build_user_row,
    clip_payload,
    clip_text,
    coerce_elapsed_ms,
    coerce_event_at,
    coerce_iso,
    delta_epoch_ms,
    epoch_to_iso,
    extract_timing,
    first_elapsed_ms,
    format_iso,
    infer_tool_kind,
    iso_delta_ms,
    normalize_usage,
    parse_iso,
    parse_tool_args,
    stringify_value,
    sum_usage,
    utc_now_iso,
)

TRAJECTORY_FILENAME = "trajectory.jsonl"
OBSERVATION_FILENAME = "observation.jsonl"
OBSERVATION_REL = "evaluation/observation.jsonl"
_TOOL_PHASES = frozenset({"start", "update"})


def _write_jsonl(
    path: Path,
    turns: Sequence[Sequence[TurnRow]],
    *,
    redaction_sentinels: tuple[str, ...] | list[str] | None = None,
) -> Path:
    from ageval.evidence.redaction import redact_value

    sentinels = tuple(s for s in (redaction_sentinels or ()) if s)
    rows = [redact_value(row, extra_sentinels=sentinels) for turn in turns for row in turn]
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    path.write_text(body, encoding="utf-8")
    return path


def write_attempt_trajectory(
    run_dir: Path,
    turns: list[list[TurnRow]],
    *,
    redaction_sentinels: tuple[str, ...] | list[str] | None = None,
) -> Path:
    """Write the Attempt trajectory: every turn's rows, in invocation order.

    The ``trajectory_seal`` winner writes this file; the engine default is this
    function. Plugins on collect/enrich shape the payloads that produced
    *turns*; they are not the author of the sealed evidence.
    """
    return _write_jsonl(
        run_dir / TRAJECTORY_FILENAME,
        turns,
        redaction_sentinels=redaction_sentinels,
    )


def write_evaluation_observation(
    run_dir: Path,
    turns: list[list[TurnRow]],
    *,
    redaction_sentinels: tuple[str, ...] | list[str] | None = None,
) -> Path:
    """Write evaluate-phase layer C. Observational — never PASS.

    Absent turns must not create the file (no-SDK evaluators stay on the
    result.json + evaluation/ tree).
    """
    return _write_jsonl(
        run_dir / OBSERVATION_REL,
        turns,
        redaction_sentinels=redaction_sentinels,
    )


def turn_rows(
    *,
    prompt: str,
    events: tuple[TrajectoryEvent, ...] | list[TrajectoryEvent],
    final_text: str,
    structured: dict[str, object] | None,
    usage: Mapping[str, object] | None,
    extra: Mapping[str, object] | None = None,
    ok: bool,
    error: str | None,
    metadata: Mapping[str, object] | None = None,
    include_user: bool = True,
) -> list[TurnRow]:
    """Fold one invocation's events into turn-level training rows.

    Consumes only events with ``schema == ageval.trajectory.event/1``. Other
    rows are ignored (vendor raw belongs in ``backend_raw/`` / ``events.jsonl``).

    Row order: user → (thought? → tool_call → observation)* →
    assistant (final) → permission* → terminal.

    ``include_user=False`` omits the user row (evaluate-phase observation:
    judge prompts often embed hidden reference text).

    ``profile_id`` on every row is the package role
    (``Agent.session(profile_id)``), not chat ``role``.
    """
    thought_parts: list[str] = []
    assistant_parts: list[str] = []
    thought_timing: TurnRow = {}
    assistant_timing: TurnRow = {}
    permission_events: list[TurnRow] = []
    tool_states: dict[str, TurnRow] = {}
    session_id: str | None = None
    producer: str | None = None
    profile_id: str | None = None
    if isinstance(metadata, Mapping):
        raw_pid = metadata.get("profile_id")
        if isinstance(raw_pid, str) and raw_pid.strip():
            profile_id = raw_pid.strip()

    for ev in events:
        if not isinstance(ev, dict) or ev.get("schema") != EVENT_SCHEMA_VERSION:
            continue
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid:
            session_id = sid
        src = ev.get("source")
        if isinstance(src, str) and src:
            producer = src

    turn_index = 1
    if isinstance(metadata, Mapping):
        raw_ti = metadata.get("turn_index")
        if isinstance(raw_ti, int) and not isinstance(raw_ti, bool) and raw_ti > 0:
            turn_index = raw_ti

    if producer is None and isinstance(metadata, Mapping):
        kind_meta = metadata.get("executor_kind") or metadata.get("plugin")
        if isinstance(kind_meta, str) and kind_meta:
            producer = kind_meta
    if producer is None:
        producer = "ageval"

    lines: list[TurnRow] = []
    if include_user:
        lines.append(
            build_user_row(
                content=prompt,
                turn_index=turn_index,
                session_id=session_id,
                source="ageval",
            )
        )

    def flush_thought() -> None:
        content = "".join(thought_parts)
        thought_parts.clear()
        timing = dict(thought_timing)
        thought_timing.clear()
        if not content:
            return
        _finalize_timing(timing)
        lines.append(
            build_thought_row(
                content=content,
                turn_index=turn_index,
                session_id=session_id,
                source=producer,
                timing=timing,
            )
        )

    def flush_assistant_burst() -> None:
        content = "".join(assistant_parts)
        assistant_parts.clear()
        timing = dict(assistant_timing)
        assistant_timing.clear()
        if not content:
            return
        _finalize_timing(timing)
        lines.append(
            build_assistant_row(
                content=content,
                turn_index=turn_index,
                session_id=session_id,
                source=producer,
                timing=timing,
            )
        )

    def flush_tools() -> None:
        for call_id, state in tool_states.items():
            _emit_tool_rows(
                lines,
                call_id=call_id,
                state=state,
                turn_index=turn_index,
                session_id=session_id,
                producer=producer,
            )
        tool_states.clear()

    for ev in events:
        if not isinstance(ev, dict) or ev.get("schema") != EVENT_SCHEMA_VERSION:
            continue
        kind = ev.get("kind")
        if kind == "text":
            text = ev.get("text") if isinstance(ev.get("text"), str) else ""
            channel = ev.get("channel")
            if channel == "thought" and text:
                flush_assistant_burst()
                flush_tools()
                thought_parts.append(text)
                _accumulate_text_timing(thought_timing, ev)
            elif channel == "assistant" and text:
                flush_thought()
                flush_tools()
                assistant_parts.append(text)
                _accumulate_text_timing(assistant_timing, ev)
        elif kind == "tool":
            flush_thought()
            flush_assistant_burst()
            _merge_tool(tool_states, ev)
        elif kind == "permission":
            flush_thought()
            flush_tools()
            permission_events.append(
                {
                    "type": "permission_decision",
                    "outcome": ev.get("outcome"),
                    "option_id": ev.get("option_id"),
                    "policy": ev.get("policy"),
                    "source": producer,
                }
            )
        # kind == opaque: events.jsonl only

    flush_thought()
    flush_tools()
    merged_assistant = (final_text if final_text else "".join(assistant_parts)).strip()
    emitted_tool = any(row.get("type") == "tool_call" for row in lines)
    if merged_assistant or not emitted_tool:
        _finalize_timing(assistant_timing)
        lines.append(
            build_assistant_row(
                content=merged_assistant,
                turn_index=turn_index,
                session_id=session_id,
                source=producer,
                timing=assistant_timing,
            )
        )
    for pe in permission_events:
        lines.append({**pe, "turn_index": turn_index, "session_id": session_id})

    lines.append(
        build_terminal_row(
            ok=ok,
            error=error,
            turn_index=turn_index,
            session_id=session_id,
            structured=structured,
            usage=usage,
            extra=extra,
            metadata=metadata,
            source="ageval",
        )
    )

    if profile_id:
        for row in lines:
            row["profile_id"] = profile_id
    return lines


def _emit_tool_rows(
    lines: list[TurnRow],
    *,
    call_id: str,
    state: TurnRow,
    turn_index: int,
    session_id: str | None,
    producer: str,
) -> None:
    _finalize_tool_state(state)
    lines.append(
        build_tool_call_row(
            tool_call_id=call_id,
            function_name=str(state.get("function_name") or "tool"),
            turn_index=turn_index,
            source=str(state.get("call_source") or producer),
            session_id=session_id,
            title=state.get("title"),
            kind=state.get("tool_kind"),
            status=state.get("status"),
            args=state.get("args"),
            timing=state,
        )
    )
    if not _should_emit_observation(state):
        return
    lines.append(
        build_observation_row(
            tool_call_id=call_id,
            turn_index=turn_index,
            source=str(state.get("obs_source") or producer),
            session_id=session_id,
            status=state.get("status"),
            content=state.get("content"),
            raw_output=state.get("raw_output"),
            timing=state,
        )
    )


def _merge_tool(tool_states: dict[str, TurnRow], ev: TrajectoryEvent) -> None:
    call_id = ev.get("tool_call_id")
    if not isinstance(call_id, str) or not call_id:
        return
    phase = ev.get("phase")
    if phase not in _TOOL_PHASES and phase is not None:
        return

    state = tool_states.setdefault(
        call_id,
        {
            "tool_call_id": call_id,
            "args": {},
            "observation_chunks": [],
        },
    )

    title = ev.get("title")
    if isinstance(title, str) and title:
        prev = state.get("title")
        if not isinstance(prev, str) or len(title) >= len(prev):
            state["title"] = title

    for key in ("function_name", "tool_kind", "status"):
        val = ev.get(key)
        if val is not None:
            state[key] = val if isinstance(val, str) else str(val)

    if ev.get("args") is not None:
        state["args"] = ev["args"] if isinstance(ev["args"], dict) else {"value": ev["args"]}
        state["args_from_event"] = True

    if ev.get("raw_output") is not None:
        state["raw_output"] = ev["raw_output"]

    src = ev.get("source")
    if isinstance(src, str) and src:
        if phase == "start" or not state.get("call_source"):
            state["call_source"] = src
        if phase == "update":
            state["obs_source"] = src

    content = ev.get("content")
    if isinstance(content, str) and content:
        chunks: list[str] = state.setdefault("observation_chunks", [])
        if not chunks or chunks[-1] != content:
            chunks.append(content)

    _merge_timing(state, ev)


def _finalize_tool_state(state: TurnRow) -> None:
    if not state.get("function_name") or state.get("function_name") == "tool":
        kind = state.get("tool_kind")
        if isinstance(kind, str) and kind and kind != "other":
            state["function_name"] = kind
        else:
            title = state.get("title")
            if isinstance(title, str) and title.strip():
                state["function_name"] = title.strip().splitlines()[0]
            else:
                state["function_name"] = "tool"

    chunks: list[str] = list(state.get("observation_chunks") or [])
    if chunks:
        state["content"] = "\n\n".join(chunks)
    if state.get("args") is None:
        state["args"] = {}
    _finalize_timing(state)


def _should_emit_observation(state: TurnRow) -> bool:
    if state.get("content"):
        return True
    if state.get("raw_output") is not None:
        return True
    status = state.get("status")
    return isinstance(status, str) and status.lower() in {"completed", "failed"}


def _accumulate_text_timing(state: TurnRow, ev: TrajectoryEvent) -> None:
    """Sum observational LLM/step duration onto the current thought/assistant burst."""
    elapsed = coerce_elapsed_ms(ev.get("elapsed_ms"))
    if elapsed is not None and elapsed > 0:
        prev = coerce_elapsed_ms(state.get("elapsed_ms")) or 0.0
        state["elapsed_ms"] = prev + elapsed
    started = coerce_iso(ev.get("started_at") or ev.get("at"))
    if started is not None and state.get("started_at") is None:
        state["started_at"] = started
    ended = coerce_iso(ev.get("ended_at") or ev.get("at"))
    if ended is not None:
        state["ended_at"] = ended


def _merge_timing(state: TurnRow, ev: TrajectoryEvent) -> None:
    elapsed = coerce_elapsed_ms(ev.get("elapsed_ms"))
    if elapsed is not None:
        state["elapsed_ms"] = elapsed

    started = coerce_iso(ev.get("started_at"))
    if started is not None and state.get("started_at") is None:
        state["started_at"] = started

    ended = coerce_iso(ev.get("ended_at"))
    if ended is not None:
        state["ended_at"] = ended
        state["ended_at_explicit"] = True

    at = coerce_iso(ev.get("at"))
    if at is None:
        return
    if state.get("started_at") is None:
        state["started_at"] = at
    if not state.get("ended_at_explicit"):
        state["ended_at"] = at


def _finalize_timing(state: TurnRow) -> None:
    if state.get("elapsed_ms") is not None:
        return
    delta = iso_delta_ms(state.get("started_at"), state.get("ended_at"))
    if delta is not None:
        state["elapsed_ms"] = delta


__all__ = [
    "DEFAULT_TEXT_CLIP",
    "EVENT_SCHEMA_VERSION",
    "OBSERVATION_FILENAME",
    "OBSERVATION_REL",
    "TRAJECTORY_FILENAME",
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
    "turn_rows",
    "utc_now_iso",
    "write_attempt_trajectory",
    "write_evaluation_observation",
]
