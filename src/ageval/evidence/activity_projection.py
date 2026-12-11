"""Project ``ActivityRecord`` streams into wire-ready chat message lists."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, TypedDict

from ageval.evidence.activity_schema import ActivityPayload, ActivityRecord

_TOOL_RESULT_ROLES = frozenset({"tool", "function"})


class WireFunction(TypedDict):
    name: str
    arguments: str


class WireToolCall(TypedDict):
    id: str
    type: str
    function: WireFunction


def _provider_tool_id(raw: Mapping[str, object]) -> str:
    for key in ("id", "tool_call_id", "call_id"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _arguments_text(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False)
    return "{}"


def openai_tool_calls(raw: object) -> list[WireToolCall]:
    """Recorded calls or miniswe actions → OpenAI ``tool_calls`` rows.

    A row without a provider id is skipped. Local ``bash_N`` ids are not invented.
    """
    if not isinstance(raw, list):
        return []
    out: list[WireToolCall] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        call_id = _provider_tool_id(item)
        if not call_id:
            continue
        function = item.get("function")
        name = ""
        arguments: object = None
        if isinstance(function, Mapping) and function.get("name"):
            name = str(function["name"])
            arguments = function.get("arguments")
        elif isinstance(item.get("name"), str) and str(item.get("name") or "").strip():
            name = str(item["name"]).strip()
            arguments = item.get("arguments")
        elif "command" in item or item.get("tool_call_id"):
            name = "bash"
            command = item.get("command")
            arguments = {"command": command if isinstance(command, str) else ""}
        if not name:
            continue
        out.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": _arguments_text(arguments)},
            }
        )
    return out


def chat_messages_for_wire(messages: object) -> Any:
    """Copy chat messages into the shape a provider accepts.

    Recorded assistant turns may be ``{role, content, extra.actions}``. Stripping
    ``extra`` before the HTTP body leaves no ``tool_calls``, and providers that
    reject assistant prefill then return 400. This attaches real OpenAI
    ``tool_calls`` and drops ``extra`` on the copy that is sent.
    """
    if not isinstance(messages, list):
        return messages
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name"}
    out: list[Any] = []
    for item in messages:
        if not isinstance(item, dict):
            out.append(item)
            continue
        copied = {key: value for key, value in item.items() if key in allowed}
        if copied.get("role") == "assistant":
            wire = openai_tool_calls(item.get("tool_calls"))
            if not wire:
                extra = item.get("extra")
                actions = extra.get("actions") if isinstance(extra, dict) else None
                wire = openai_tool_calls(actions)
            if wire:
                copied["tool_calls"] = wire
        out.append(copied)
    return out


def project_messages(records: list[ActivityRecord], session_id: str) -> list[ActivityPayload]:
    """Fold one session's log into a message list, honoring compaction.

    Each completed tool result is emitted once. Its ``tool_call_id`` is the
    provider id on the preceding assistant message, paired in order. The next
    model turn's in-flight tail is the same result again and is not copied.
    """
    session = [record for record in records if record.payload.get("session_id") == session_id]
    skip_through = 0
    out: list[ActivityPayload] = []
    compactions = [
        record for record in session if record.kind == "compaction" and record.status == "completed"
    ]
    if compactions:
        last = compactions[-1]
        raw_skip = last.payload.get("replaces_through_seq")
        if isinstance(raw_skip, int) and not isinstance(raw_skip, bool):
            skip_through = raw_skip
        summary = last.payload.get("summary_messages")
        if isinstance(summary, list):
            out.extend(dict(item) for item in summary if isinstance(item, dict))
    inflight_delta = {
        record.request_id: record
        for record in session
        if record.kind == "model_turn" and record.status == "in_flight"
    }
    pending_ids: list[str] = []
    pending_index = 0
    tools_since_assistant = 0
    for record in session:
        if record.seq <= skip_through or record.status != "completed":
            continue
        if record.kind == "model_turn":
            delta = inflight_delta.get(record.request_id)
            if delta is not None:
                messages = delta.payload.get("delta_messages")
                if isinstance(messages, list):
                    for item in messages:
                        if not isinstance(item, dict):
                            continue
                        role = str(item.get("role") or "")
                        if tools_since_assistant > 0 and role in _TOOL_RESULT_ROLES:
                            continue
                        out.append(dict(item))
            assistant: ActivityPayload = {
                "role": "assistant",
                "content": record.payload.get("assistant_text") or "",
            }
            thought = record.payload.get("thought")
            if isinstance(thought, str) and thought:
                assistant["thought"] = thought
            wire = openai_tool_calls(record.payload.get("tool_calls"))
            if wire:
                assistant["tool_calls"] = wire
            out.append(assistant)
            pending_ids = [str(call["id"]) for call in wire]
            pending_index = 0
            tools_since_assistant = 0
        elif record.kind == "tool_call":
            call_id = record.payload.get("tool_call_id")
            if pending_index < len(pending_ids):
                call_id = pending_ids[pending_index]
                pending_index += 1
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": record.payload.get("content") or "",
                }
            )
            tools_since_assistant += 1
    return out


__all__ = [
    "WireFunction",
    "WireToolCall",
    "chat_messages_for_wire",
    "openai_tool_calls",
    "project_messages",
]
