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
from typing import Any

from ageval.evidence.schema import EVENT_SCHEMA_VERSION
from ageval.evidence.trajectory_events import (
    DEFAULT_TEXT_CLIP,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    clip_text,
    coerce_elapsed_ms,
    coerce_iso,
    extract_timing,
    iso_delta_ms,
    parse_tool_args,
)

type TurnRow = dict[str, Any]

TRAJECTORY_FILENAME = "trajectory.jsonl"
OBSERVATION_REL = "evaluation/observation.jsonl"
_TOOL_PHASES = frozenset({"start", "update"})
_TURN_KEEP = frozenset({"type", "role", "turn_index", "source"})
_TOOL_KEEP = frozenset({"type", "tool_call_id", "turn_index", "source"})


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
    """Write the Attempt trajectory: every turn's rows, in invocation order."""
    return _write_jsonl(
        run_dir / TRAJECTORY_FILENAME, turns, redaction_sentinels=redaction_sentinels
    )


def write_evaluation_observation(
    run_dir: Path,
    turns: list[list[TurnRow]],
    *,
    redaction_sentinels: tuple[str, ...] | list[str] | None = None,
) -> Path:
    """Write evaluate-phase layer C. Observational — never PASS."""
    return _write_jsonl(run_dir / OBSERVATION_REL, turns, redaction_sentinels=redaction_sentinels)


def _timed_row(
    row: TurnRow, *, timing: Mapping[str, object] | None, keep: frozenset[str]
) -> TurnRow:
    if timing:
        if (elapsed := coerce_elapsed_ms(timing.get("elapsed_ms"))) is not None and elapsed > 0:
            row["elapsed_ms"] = elapsed
        for key in ("started_at", "ended_at"):
            if isinstance(val := timing.get(key), str) and val:
                row[key] = val
    return {k: v for k, v in row.items() if v is not None or k in keep}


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
    """Fold one invocation's ``ageval.trajectory.event/1`` events into turn rows.

    Row order: user -> (thought? -> tool_call -> observation)* ->
    assistant (final) -> permission* -> terminal.
    """
    meta_map = metadata if isinstance(metadata, Mapping) else None
    raw_pid = meta_map.get("profile_id") if meta_map else None
    profile_id = raw_pid.strip() if isinstance(raw_pid, str) and raw_pid.strip() else None
    raw_ti = meta_map.get("turn_index") if meta_map else None
    turn_index = (
        raw_ti if isinstance(raw_ti, int) and not isinstance(raw_ti, bool) and raw_ti > 0 else 1
    )

    valid = [
        ev for ev in events if isinstance(ev, dict) and ev.get("schema") == EVENT_SCHEMA_VERSION
    ]
    session_id: str | None = None
    producer: str | None = None
    for ev in valid:
        if isinstance(sid := ev.get("session_id"), str) and sid:
            session_id = sid
        if isinstance(src := ev.get("source"), str) and src:
            producer = src
    if producer is None and meta_map:
        kind_meta = meta_map.get("executor_kind") or meta_map.get("plugin")
        if isinstance(kind_meta, str) and kind_meta:
            producer = kind_meta
    producer = producer or "ageval"

    lines: list[TurnRow] = []
    if include_user:
        lines.append(
            {
                "type": "turn",
                "role": "user",
                "content": prompt,
                "turn_index": turn_index,
                "session_id": session_id,
                "source": "ageval",
            }
        )

    thought_parts: list[str] = []
    assistant_parts: list[str] = []
    thought_timing: TurnRow = {}
    assistant_timing: TurnRow = {}
    permission_events: list[TurnRow] = []
    tool_states: dict[str, TurnRow] = {}

    def flush_text(parts: list[str], timing: TurnRow, *, part: str | None = None) -> None:
        content = "".join(parts)
        parts.clear()
        snap = dict(timing)
        timing.clear()
        if not content:
            return
        _finalize_timing(snap)
        row: TurnRow = {
            "type": "turn",
            "role": "assistant",
            "content": content,
            "turn_index": turn_index,
            "session_id": session_id,
            "source": producer,
        }
        if part is not None:
            row["part"] = part
        lines.append(_timed_row(row, timing=snap, keep=_TURN_KEEP))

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

    for ev in valid:
        kind = ev.get("kind")
        if kind == "text":
            text = ev.get("text") if isinstance(ev.get("text"), str) else ""
            channel = ev.get("channel")
            if channel == "thought" and text:
                flush_text(assistant_parts, assistant_timing)
                flush_tools()
                thought_parts.append(text)
                _accumulate_text_timing(thought_timing, ev)
            elif channel == "assistant" and text:
                flush_text(thought_parts, thought_timing, part="thought")
                flush_tools()
                assistant_parts.append(text)
                _accumulate_text_timing(assistant_timing, ev)
        elif kind == "tool":
            flush_text(thought_parts, thought_timing, part="thought")
            flush_text(assistant_parts, assistant_timing)
            _merge_tool(tool_states, ev)
        elif kind == "permission":
            flush_text(thought_parts, thought_timing, part="thought")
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

    flush_text(thought_parts, thought_timing, part="thought")
    flush_tools()
    merged_assistant = (final_text if final_text else "".join(assistant_parts)).strip()
    if merged_assistant or not any(row.get("type") == "tool_call" for row in lines):
        _finalize_timing(assistant_timing)
        lines.append(
            _timed_row(
                {
                    "type": "turn",
                    "role": "assistant",
                    "content": merged_assistant,
                    "turn_index": turn_index,
                    "session_id": session_id,
                    "source": producer,
                },
                timing=assistant_timing,
                keep=_TURN_KEEP,
            )
        )
    for pe in permission_events:
        lines.append({**pe, "turn_index": turn_index, "session_id": session_id})

    meta_out: TurnRow = dict(meta_map) if meta_map else {}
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
        "source": "ageval",
    }
    if isinstance(extra, Mapping) and extra:
        terminal["extra"] = dict(extra)
    if meta_out:
        elapsed = coerce_elapsed_ms(meta_out.get("elapsed_ms"))
        if elapsed is None:
            elapsed = coerce_elapsed_ms(meta_out.get("latency_ms"))
        if elapsed is not None:
            terminal["elapsed_ms"] = elapsed
    lines.append(terminal)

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
    if not state.get("function_name") or state.get("function_name") == "tool":
        kind = state.get("tool_kind")
        title = state.get("title")
        if isinstance(kind, str) and kind and kind != "other":
            state["function_name"] = kind
        elif isinstance(title, str) and title.strip():
            state["function_name"] = title.strip().splitlines()[0]
        else:
            state["function_name"] = "tool"
    if chunks := list(state.get("observation_chunks") or ()):
        state["content"] = "\n\n".join(chunks)
    _finalize_timing(state)

    call_row: TurnRow = {
        "type": "tool_call",
        "tool_call_id": call_id,
        "title": state.get("title"),
        "function_name": str(state.get("function_name") or "tool"),
        "kind": state.get("tool_kind"),
        "status": state.get("status"),
        "args": dict(state["args"]) if isinstance(state.get("args"), Mapping) else {},
        "turn_index": turn_index,
        "session_id": session_id,
        "source": str(state.get("call_source") or producer),
    }
    lines.append(_timed_row(call_row, timing=state, keep=_TOOL_KEEP))

    status = state.get("status")
    has_obs = (
        bool(state.get("content"))
        or state.get("raw_output") is not None
        or (isinstance(status, str) and status.lower() in {"completed", "failed"})
    )
    if not has_obs:
        return
    obs_row: TurnRow = {
        "type": "observation",
        "tool_call_id": call_id,
        "status": status,
        "turn_index": turn_index,
        "session_id": session_id,
        "source": str(state.get("obs_source") or producer),
    }
    if state.get("content") is not None:
        obs_row["content"] = state["content"]
    if state.get("raw_output") is not None:
        obs_row["raw_output"] = state["raw_output"]
    lines.append(_timed_row(obs_row, timing=state, keep=_TOOL_KEEP))


def _merge_tool(tool_states: dict[str, TurnRow], ev: TrajectoryEvent) -> None:
    call_id = ev.get("tool_call_id")
    if not isinstance(call_id, str) or not call_id:
        return
    phase = ev.get("phase")
    if phase not in _TOOL_PHASES and phase is not None:
        return
    state = tool_states.setdefault(
        call_id, {"tool_call_id": call_id, "args": {}, "observation_chunks": []}
    )
    if isinstance(title := ev.get("title"), str) and title:
        prev = state.get("title")
        if not isinstance(prev, str) or len(title) >= len(prev):
            state["title"] = title
    for key in ("function_name", "tool_kind", "status"):
        if (val := ev.get(key)) is not None:
            state[key] = val if isinstance(val, str) else str(val)
    if ev.get("args") is not None:
        state["args"] = ev["args"] if isinstance(ev["args"], dict) else {"value": ev["args"]}
    if ev.get("raw_output") is not None:
        state["raw_output"] = ev["raw_output"]
    if isinstance(src := ev.get("source"), str) and src:
        if phase == "start" or not state.get("call_source"):
            state["call_source"] = src
        if phase == "update":
            state["obs_source"] = src
    if isinstance(content := ev.get("content"), str) and content:
        chunks: list[str] = state.setdefault("observation_chunks", [])
        if not chunks or chunks[-1] != content:
            chunks.append(content)
    _merge_timing(state, ev)


def _accumulate_text_timing(state: TurnRow, ev: TrajectoryEvent) -> None:
    if (elapsed := coerce_elapsed_ms(ev.get("elapsed_ms"))) is not None and elapsed > 0:
        state["elapsed_ms"] = (coerce_elapsed_ms(state.get("elapsed_ms")) or 0.0) + elapsed
    if (
        state.get("started_at") is None
        and (started := coerce_iso(ev.get("started_at") or ev.get("at"))) is not None
    ):
        state["started_at"] = started
    if (ended := coerce_iso(ev.get("ended_at") or ev.get("at"))) is not None:
        state["ended_at"] = ended


def _merge_timing(state: TurnRow, ev: TrajectoryEvent) -> None:
    if (elapsed := coerce_elapsed_ms(ev.get("elapsed_ms"))) is not None:
        state["elapsed_ms"] = elapsed
    if (
        state.get("started_at") is None
        and (started := coerce_iso(ev.get("started_at"))) is not None
    ):
        state["started_at"] = started
    if (ended := coerce_iso(ev.get("ended_at"))) is not None:
        state["ended_at"] = ended
        state["ended_at_explicit"] = True
    if (at := coerce_iso(ev.get("at"))) is not None:
        if state.get("started_at") is None:
            state["started_at"] = at
        if not state.get("ended_at_explicit"):
            state["ended_at"] = at


def _finalize_timing(state: TurnRow) -> None:
    if (
        state.get("elapsed_ms") is None
        and (delta := iso_delta_ms(state.get("started_at"), state.get("ended_at"))) is not None
    ):
        state["elapsed_ms"] = delta


__all__ = [
    "DEFAULT_TEXT_CLIP",
    "EVENT_SCHEMA_VERSION",
    "OBSERVATION_REL",
    "TRAJECTORY_FILENAME",
    "TrajectoryEvent",
    "TrajectoryEventBuilder",
    "TurnRow",
    "clip_text",
    "extract_timing",
    "parse_tool_args",
    "turn_rows",
    "write_attempt_trajectory",
    "write_evaluation_observation",
]
