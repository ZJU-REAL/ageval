"""Map mini-swe-agent messages to ``ageval.trajectory.event/1``.

Shape matches Core fold / Viewer: ``kind: tool`` + ``tool_call_id`` +
``phase: start|update`` (same contract as openai-http). No ACP
``session_update``.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Literal

from ageval.evidence.trajectory import (
    DEFAULT_TEXT_CLIP,
    EVENT_SCHEMA_VERSION,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    clip_text,
)

SCHEMA = EVENT_SCHEMA_VERSION
_SOURCE = "miniswe"


def _as_mapping(raw: object) -> Mapping[str, object]:
    return raw if isinstance(raw, Mapping) else {}


def _actions_from_message(
    raw: Mapping[str, object], extra: Mapping[str, object]
) -> list[dict[str, object]]:
    actions = extra.get("actions")
    if isinstance(actions, list):
        out = [dict(a) for a in actions if isinstance(a, Mapping)]
        if out:
            return out
    tcs = raw.get("tool_calls")
    if not isinstance(tcs, list):
        return []
    parsed: list[dict[str, object]] = []
    for tc in tcs:
        if not isinstance(tc, Mapping):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
        args = fn.get("arguments")
        cmd = ""
        if isinstance(args, Mapping):
            cmd = str(args.get("command") or "")
        elif isinstance(args, str) and args.strip():
            try:
                obj = json.loads(args)
            except json.JSONDecodeError:
                cmd = args
            else:
                cmd = str(obj.get("command") or "") if isinstance(obj, dict) else args
        parsed.append({"command": cmd, "tool_call_id": str(tc.get("id") or "")})
    return parsed


def _thought_text(raw: Mapping[str, object]) -> str:
    """OpenAI-compatible thinking text. Not provider-specific."""
    for key in ("reasoning_content", "reasoning"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return clip_text(value.strip(), limit=DEFAULT_TEXT_CLIP, tail=True)
    return ""


def _responses_thought(raw: Mapping[str, object]) -> str:
    thought = _thought_text(raw)
    if thought:
        return thought
    output = raw.get("output")
    if not isinstance(output, list):
        return ""
    for item in output:
        if not isinstance(item, Mapping):
            continue
        if item.get("type") == "reasoning":
            thought = _thought_text(item) or thought
        summary = item.get("summary")
        if isinstance(summary, list):
            bits = [str(s.get("text") or s) for s in summary if isinstance(s, (dict, str))]
            if bits:
                thought = clip_text(" ".join(bits).strip(), limit=DEFAULT_TEXT_CLIP, tail=True)
    return thought


def _action_call_id(action: Mapping[str, object], *, next_seq: int, index: int) -> str:
    for key in ("tool_call_id", "id", "call_id"):
        raw = action.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return f"miniswe_{next_seq}_{index}"


def _emit_bash_actions(
    builder: TrajectoryEventBuilder,
    pending: deque[str],
    raw: Mapping[str, object],
    extra: Mapping[str, object],
) -> None:
    pending.clear()
    for i, action in enumerate(_actions_from_message(raw, extra)):
        call_id = _action_call_id(action, next_seq=builder.seq + 1, index=i)
        pending.append(call_id)
        cmd = str(action.get("command") or action.get("cmd") or "")
        builder.tool_call(
            call_id,
            function_name="bash",
            title="bash",
            args={"command": cmd},
            status="pending",
        )


def _emit_observation(
    builder: TrajectoryEventBuilder,
    pending: deque[str],
    *,
    raw_id: object,
    returncode: object,
    content: str,
    raw_output: object,
) -> None:
    if isinstance(raw_id, str) and raw_id.strip():
        call_id = raw_id.strip()
    elif pending:
        call_id = pending.popleft()
    else:
        call_id = f"miniswe_{builder.seq + 1}_obs"
    try:
        code = int(str(returncode)) if not isinstance(returncode, int) else returncode
    except (TypeError, ValueError):
        code = 1
    normalized_raw = (
        None
        if raw_output is None
        else (raw_output if isinstance(raw_output, str) else str(raw_output))
    )
    builder.observation(
        call_id,
        function_name="bash",
        title="bash",
        content=clip_text(content, limit=DEFAULT_TEXT_CLIP),
        status="completed" if code == 0 else "failed",
        raw_output=normalized_raw,
    )


def to_ageval_trajectory_events(
    messages: Sequence[Mapping[str, object]],
    *,
    session_id: str = "miniswe",
) -> list[TrajectoryEvent]:
    builder = TrajectoryEventBuilder(source=_SOURCE, session_id=session_id)
    pending: deque[str] = deque()
    for raw in messages:
        if not isinstance(raw, Mapping):
            continue
        role = str(raw.get("role") or "")
        extra = _as_mapping(raw.get("extra"))
        rc = extra.get("returncode")
        msg_type = str(raw.get("type") or "")

        # Responses API observation (function_call_output) — no chat role.
        if msg_type == "function_call_output" and rc is not None:
            raw_output = extra.get("raw_output")
            if raw_output is None:
                raw_output = extra.get("output")
            _emit_observation(
                builder,
                pending,
                raw_id=raw.get("call_id") or raw.get("tool_call_id"),
                returncode=rc,
                content=str(
                    raw.get("output") or raw.get("content") or extra.get("raw_output") or ""
                ),
                raw_output=raw_output,
            )
            continue

        # Responses API model turn (object=response) with extra.actions from LitellmResponseModel.
        if raw.get("object") == "response" or (
            isinstance(raw.get("output"), list) and isinstance(extra.get("actions"), list)
        ):
            thought = _responses_thought(raw)
            if thought:
                builder.thought(thought)
            _emit_bash_actions(builder, pending, raw, extra)
            continue

        if role in {"system", "user"} and rc is None:
            channel: Literal["system", "user"] = "system" if role == "system" else "user"
            builder.text(channel, str(raw.get("content") or ""), clip=DEFAULT_TEXT_CLIP)
            continue

        if role == "assistant":
            thought = _thought_text(raw)
            if thought:
                builder.thought(thought)
            spoken = raw.get("content")
            spoken_text = spoken.strip() if isinstance(spoken, str) else ""
            if spoken_text:
                builder.assistant(spoken_text, clip=DEFAULT_TEXT_CLIP)
            _emit_bash_actions(builder, pending, raw, extra)
            continue

        if role in {"tool", "user"} and rc is not None:
            raw_output = extra.get("raw_output")
            if raw_output is None:
                raw_output = extra.get("output")
            _emit_observation(
                builder,
                pending,
                raw_id=raw.get("tool_call_id"),
                returncode=rc,
                content=str(
                    raw.get("content") or extra.get("output") or extra.get("raw_output") or ""
                ),
                raw_output=raw_output,
            )
            continue

        if role == "exit":
            builder.text("exit", str(raw.get("content") or extra.get("exit_status") or ""))
    return builder.events
