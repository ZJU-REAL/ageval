"""Shared OpenAI wire helpers: Chat Completions & Responses API SSE assembly and parsing."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ageval.plugins.http_transport.errors import (
    StreamProtocolError,
    provider_error_details,
    sanitize_code,
)
from ageval.plugins.http_transport.sse import MAX_BUFFER, MAX_EVENTS
from ageval.plugins.http_transport.stall_watch import DeltaSink, StreamSnapshot

_FINISH_OK = frozenset({"stop", "tool_calls"})


# ---------------------------------------------------------------------------
# Tool & message wire conversion
# ---------------------------------------------------------------------------


_CHAT_BODY_SKIP = frozenset(
    {
        "model",
        "messages",
        "tools",
        "api_key",
        "api_base",
        "timeout",
        "drop_params",
        "client",
        "stream",
    }
)


def build_openai_chat_payload(
    *,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    extra_body: Mapping[str, Any] | None = None,
    stream: bool = True,
) -> dict[str, Any]:
    """Build an OpenAI Chat Completions JSON request payload."""
    payload: dict[str, Any] = {"model": model, "messages": messages}
    if tools is not None:
        payload["tools"] = tools
    if extra_body:
        payload.update({k: v for k, v in extra_body.items() if k not in _CHAT_BODY_SKIP})
    if stream:
        payload["stream"] = True
        so = payload.get("stream_options")
        payload["stream_options"] = (
            {**so, "include_usage": so.get("include_usage", True)}
            if isinstance(so, Mapping)
            else {"include_usage": True}
        )
    return payload


def normalize_openai_tools(tools: Sequence[Mapping[str, Any]] | None) -> list[dict[str, object]]:
    """Normalize tool specs into OpenAI Chat ``{"type": "function", "function": ...}`` rows."""
    if not isinstance(tools, Sequence) or isinstance(tools, (str, bytes)):
        return []
    out: list[dict[str, object]] = []
    for item in tools:
        if not isinstance(item, Mapping):
            continue
        if item.get("type") == "function" and isinstance(item.get("function"), Mapping):
            out.append(dict(item))
            continue
        name = str(item.get("name") or "")
        if not name:
            fn = item.get("function")
            if isinstance(fn, Mapping):
                name = str(fn.get("name") or "")
                if name:
                    out.append({"type": "function", "function": dict(fn)})
            continue
        spec: dict[str, object] = {"name": name}
        if item.get("description"):
            spec["description"] = item["description"]
        if isinstance(item.get("parameters"), Mapping):
            spec["parameters"] = dict(item["parameters"])
        out.append({"type": "function", "function": spec})
    return out


def responses_tools(catalog: Sequence[Mapping[str, Any]]) -> list[dict[str, object]]:
    """Chat-shaped tool rows to the flat Responses shape."""
    out: list[dict[str, object]] = []
    for row in catalog:
        fn = row.get("function")
        if not isinstance(fn, Mapping) or not fn.get("name"):
            continue
        flat: dict[str, object] = {"type": "function", "name": str(fn["name"])}
        if fn.get("description"):
            flat["description"] = fn["description"]
        if isinstance(fn.get("parameters"), Mapping):
            flat["parameters"] = dict(fn["parameters"])
        out.append(flat)
    return out


def _responses_function_calls(raw: Any) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, object]] = []
    for call in raw:
        if not isinstance(call, Mapping):
            continue
        fn = call.get("function") if isinstance(call.get("function"), Mapping) else call
        if not isinstance(fn, Mapping):
            continue
        name = str(fn.get("name") or "")
        if not name:
            continue
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False)
        out.append(
            {
                "type": "function_call",
                "call_id": str(call.get("id") or call.get("call_id") or ""),
                "name": name,
                "arguments": args,
            }
        )
    return out


def responses_input_from_messages(
    prompt: str, messages: Sequence[Mapping[str, Any]] | None
) -> str | list[dict[str, object]]:
    """Responses ``input``. A bare prompt stays a string; history becomes items."""
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        return prompt
    rows = [dict(item) for item in messages if isinstance(item, Mapping)]
    if not rows:
        return prompt
    items: list[dict[str, object]] = []
    for item in rows:
        role = str(item.get("role") or "user")
        content = item.get("content")
        if content is None:
            text = ""
        elif isinstance(content, str):
            text = content
        else:
            text = json.dumps(content, ensure_ascii=False)
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": str(item.get("tool_call_id") or ""),
                    "output": text,
                }
            )
            continue
        calls = _responses_function_calls(item.get("tool_calls")) if role == "assistant" else []
        if text or not calls:
            items.append(
                {
                    "type": "message",
                    "role": "assistant" if role == "assistant" else "user",
                    "content": text,
                }
            )
        items.extend(calls)
    return items


def sanitize_responses_input(input_items: Any) -> Any:
    """Strip gateway-hanging replay keys (``id``, ``phase``, ``status``, nulls)."""
    if isinstance(input_items, str) or not isinstance(input_items, list):
        return input_items
    drop_keys = frozenset({"id", "phase", "status"})
    out: list[Any] = []
    for item in input_items:
        if not isinstance(item, dict):
            out.append(item)
            continue
        out.append(
            {
                key: value
                for key, value in item.items()
                if key not in drop_keys and value is not None
            }
        )
    return out


# ---------------------------------------------------------------------------
# Non-stream / assembled payload projection
# ---------------------------------------------------------------------------


def parse_tool_calls(raw: Any) -> tuple[dict[str, object], ...]:
    """Chat ``message.tool_calls`` rows to ``{id, name, arguments}`` tuples."""
    if not isinstance(raw, list):
        return ()
    out: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
        if not isinstance(fn, Mapping):
            continue
        name = str(fn.get("name") or item.get("name") or "")
        if not name:
            continue
        args: Any = fn.get("arguments") if "arguments" in fn else item.get("arguments")
        if isinstance(args, str):
            try:
                parsed = json.loads(args)
            except json.JSONDecodeError:
                parsed = {}
            args = parsed if isinstance(parsed, dict) else {}
        elif not isinstance(args, dict):
            args = {}
        call_id = str(item.get("id") or "") or f"call_{len(out) + 1}"
        out.append({"id": call_id, "name": name, "arguments": args})
    return tuple(out)


def chat_text_and_calls(
    raw: Mapping[str, Any], *, fallback_dump: bool = True
) -> tuple[str, str, tuple[dict[str, object], ...]]:
    """Read one Chat Completions response document into ``(text, thought, tool_calls)``."""
    message: Mapping[str, Any] = {}
    try:
        choice0 = raw["choices"][0]
        found = choice0["message"]
        if isinstance(found, Mapping):
            message = found
    except (KeyError, IndexError, TypeError):
        message = {}
    text = message.get("content") if isinstance(message.get("content"), str) else ""
    if fallback_dump and not text and not message:
        text = json.dumps(raw)[:4000]
    thought = ""
    for key in ("reasoning_content", "reasoning"):
        raw_thought = message.get(key)
        if isinstance(raw_thought, str) and raw_thought.strip():
            thought = raw_thought
            break
    return text or "", thought, parse_tool_calls(message.get("tool_calls"))


def responses_text_and_calls(
    raw: Mapping[str, Any],
) -> tuple[str, str, tuple[dict[str, object], ...]]:
    """Read Responses ``output`` text, reasoning, and function calls."""
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[dict[str, object]] = []
    output = raw.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, Mapping):
                continue
            kind = str(item.get("type") or "")
            if kind == "reasoning":
                before = len(thoughts)
                summary = item.get("summary")
                if isinstance(summary, list):
                    for part in summary:
                        if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                            thoughts.append(part["text"])
                elif isinstance(item.get("content"), str):
                    thoughts.append(item["content"])
                if len(thoughts) == before:
                    content = item.get("content")
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                                thoughts.append(part["text"])
                continue
            if kind == "function_call":
                name = str(item.get("name") or "")
                if not name:
                    continue
                args: Any = item.get("arguments")
                if isinstance(args, str):
                    try:
                        parsed = json.loads(args)
                    except json.JSONDecodeError:
                        parsed = {}
                    args = parsed if isinstance(parsed, dict) else {}
                elif not isinstance(args, dict):
                    args = {}
                call_id = (
                    str(item.get("call_id") or item.get("id") or "") or f"call_{len(calls) + 1}"
                )
                calls.append({"id": call_id, "name": name, "arguments": args})
                continue
            content = item.get("content")
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, Mapping):
                        continue
                    if part.get("type") in {"output_text", "text"} and isinstance(
                        part.get("text"), str
                    ):
                        texts.append(part["text"])
            elif isinstance(content, str):
                texts.append(content)
            elif isinstance(item.get("text"), str):
                texts.append(item["text"])
    if not texts and isinstance(raw.get("output_text"), str):
        texts.append(raw["output_text"])
    return "".join(texts), "\n".join(thoughts), tuple(calls)


# ---------------------------------------------------------------------------
# Streaming Chat Completions & Responses API assemblers (StreamConsumer)
# ---------------------------------------------------------------------------


@dataclass
class _ChatTool:
    id: str = ""
    call_type: str = "function"
    name: str = ""
    arguments: str = ""


@dataclass
class _ChatChoice:
    content: list[str] = field(default_factory=list)
    thought: list[str] = field(default_factory=list)
    tools: dict[int, _ChatTool] = field(default_factory=dict)
    finish: str | None = None


class ChatAssembler:
    """Fold ``chat.completion.chunk`` frames into one Chat Completions body."""

    def __init__(
        self,
        delta_sink: DeltaSink | None = None,
        *,
        source: str = "openai-http",
    ) -> None:
        self._sink = delta_sink
        self._source = source
        self._choices: dict[int, _ChatChoice] = {}
        self._identity: dict[str, object] = {}
        self._usage: dict[str, object] | None = None
        self._events: list[dict[str, object]] = []
        self._characters = 0
        self._error_details: dict[str, object] | None = None
        self.done = False

    def feed(self, frame: str, *, at: str) -> dict[str, int]:
        if frame == "[DONE]":
            self.done = True
            return {}
        try:
            obj = json.loads(frame)
        except json.JSONDecodeError as exc:
            raise StreamProtocolError("stream_bad_json") from exc
        if not isinstance(obj, dict):
            raise StreamProtocolError("stream_not_object")
        if obj.get("error") is not None:
            details = provider_error_details(obj, terminal="error_event")
            self._error_details = details
            raise StreamProtocolError("stream_upstream_error", details=details)
        for key in ("id", "model", "created", "system_fingerprint"):
            if key in obj:
                self._identity[key] = obj[key]
        if isinstance(obj.get("usage"), dict):
            self._usage = dict(obj["usage"])
        choices = obj.get("choices", [])
        if not isinstance(choices, list):
            raise StreamProtocolError("stream_choices_invalid")
        progress: dict[str, int] = {}
        for choice in choices:
            if not isinstance(choice, dict):
                raise StreamProtocolError("stream_choice_invalid")
            index = _choice_index(choice.get("index", 0))
            state = self._choices.setdefault(index, _ChatChoice())
            delta = choice.get("delta", {})
            if delta is None:
                delta = {}
            if not isinstance(delta, dict):
                raise StreamProtocolError("stream_delta_invalid")
            self._text_delta(state, delta, index=index, progress=progress, at=at)
            self._tool_delta(state, delta, index=index, progress=progress)
            reason = choice.get("finish_reason")
            if reason is not None:
                if not isinstance(reason, str):
                    raise StreamProtocolError("stream_finish_invalid")
                state.finish = reason
        if self._characters > MAX_BUFFER or len(self._events) > MAX_EVENTS:
            raise StreamProtocolError("stream_output_too_large")
        return progress

    def finish(self) -> dict[str, object]:
        if not self.done:
            raise StreamProtocolError("stream_missing_done")
        if 0 not in self._choices:
            raise StreamProtocolError("stream_missing_choice")
        rendered: list[dict[str, object]] = []
        for index in sorted(self._choices):
            state = self._choices[index]
            if state.finish is None:
                raise StreamProtocolError("stream_missing_finish")
            if index == 0:
                if state.finish not in _FINISH_OK:
                    self._error_details = {
                        "origin": "provider_incomplete",
                        "terminal": "chat_finish",
                        "stop_reason": sanitize_code(state.finish),
                    }
                _validate_finish(state)
            rendered.append(self._choice_document(index, state))
        raw: dict[str, object] = {
            **self._identity,
            "object": "chat.completion",
            "choices": rendered,
        }
        if self._usage is not None:
            raw["usage"] = dict(self._usage)
        return raw

    def snapshot(self) -> StreamSnapshot:
        state = self._choices.get(0)
        if state is None:
            return StreamSnapshot(status="incomplete", error_details=self._error_details)
        return StreamSnapshot(
            text="".join(state.content),
            thought="".join(state.thought),
            tool_calls=_partial_tool_calls(state),
            usage=dict(self._usage) if self._usage is not None else None,
            stop_reason=state.finish,
            status="incomplete",
            events=tuple(self._events),
            error_details=self._error_details,
        )

    def _text_delta(
        self,
        state: _ChatChoice,
        delta: Mapping[str, Any],
        *,
        index: int,
        progress: dict[str, int],
        at: str,
    ) -> None:
        for key, channel, target, metric in (
            ("content", "assistant", state.content, "assistant_chars"),
            ("reasoning_content", "thought", state.thought, "thought_chars"),
            ("reasoning", "thought", state.thought, "thought_chars"),
        ):
            part = delta.get(key)
            if part is None or part == "":
                continue
            if not isinstance(part, str):
                raise StreamProtocolError("stream_text_invalid")
            target.append(part)
            self._characters += len(part)
            progress[metric] = progress.get(metric, 0) + len(part)
            self._event(channel, part, at=at, index=index)

    def _tool_delta(
        self,
        state: _ChatChoice,
        delta: Mapping[str, Any],
        *,
        index: int,
        progress: dict[str, int],
    ) -> None:
        calls = delta.get("tool_calls", [])
        if calls is None:
            return
        if not isinstance(calls, list):
            raise StreamProtocolError("stream_tools_invalid")
        for call in calls:
            if not isinstance(call, Mapping):
                raise StreamProtocolError("stream_tool_invalid")
            tool_index = call.get("index")
            if isinstance(tool_index, bool) or not isinstance(tool_index, int) or tool_index < 0:
                raise StreamProtocolError("stream_tool_index_invalid")
            tool = state.tools.setdefault(tool_index, _ChatTool())
            part_id = call.get("id")
            if isinstance(part_id, str) and part_id and not tool.id:
                tool.id = part_id
            part_type = call.get("type")
            if isinstance(part_type, str) and part_type:
                tool.call_type = part_type
            fn = call.get("function")
            if fn is None:
                continue
            if not isinstance(fn, Mapping):
                raise StreamProtocolError("stream_tool_function_invalid")
            part_name = fn.get("name")
            if part_name is not None:
                if not isinstance(part_name, str):
                    raise StreamProtocolError("stream_tool_fragment_invalid")
                tool.name += part_name
            part_args = fn.get("arguments")
            if part_args is not None:
                if not isinstance(part_args, str):
                    raise StreamProtocolError("stream_tool_fragment_invalid")
                tool.arguments += part_args
                self._characters += len(part_args)
                progress["tool_chars"] = progress.get("tool_chars", 0) + len(part_args)
                if index == 0 and self._sink is not None:
                    self._sink.append(
                        "tool",
                        part_args,
                        tool_index=tool_index,
                        tool_call_id=tool.id or None,
                    )

    def _event(self, channel: str, text: str, *, at: str, index: int) -> None:
        if index != 0:
            return
        self._events.append(
            {
                "kind": "text",
                "channel": channel,
                "text": text,
                "source": self._source,
                "at": at,
            }
        )
        if self._sink is not None:
            self._sink.append(channel, text)

    def _choice_document(self, index: int, state: _ChatChoice) -> dict[str, object]:
        calls = _final_tool_calls(state)
        content = "".join(state.content)
        message: dict[str, object] = {
            "role": "assistant",
            "content": content if content or not calls else None,
        }
        thought = "".join(state.thought)
        if thought:
            message["reasoning_content"] = thought
        if calls:
            message["tool_calls"] = calls
        return {"index": index, "message": message, "finish_reason": state.finish}


class _ResponseItem:
    def __init__(self, index: int, item: Mapping[str, Any]) -> None:
        self.index = index
        self.item = dict(item)
        self.content: dict[int, dict[str, object]] = {}
        self.summary: dict[int, dict[str, object]] = {}
        self.reasoning_text: dict[int, dict[str, object]] = {}
        self.arguments: list[str] = []
        self.kind = str(item.get("type") or "")
        self.item_id = str(item.get("id") or "")
        self.call_id = str(item.get("call_id") or "")
        self.name = str(item.get("name") or "")
        self.absorb(item)

    def absorb(self, item: Mapping[str, Any]) -> None:
        kind = str(item.get("type") or self.kind)
        if kind:
            self.kind = kind
            self.item["type"] = kind
        for key in ("id", "call_id", "name", "role", "status"):
            value = item.get(key)
            if isinstance(value, str) and value:
                self.item[key] = value
                if key == "id":
                    self.item_id = value
                elif key == "call_id":
                    self.call_id = value
                elif key == "name":
                    self.name = value
        content = item.get("content")
        if isinstance(content, list):
            parts = {
                idx: dict(part) for idx, part in enumerate(content) if isinstance(part, Mapping)
            }
            if parts:
                self.content = parts
        summary = item.get("summary")
        if isinstance(summary, list):
            parts = {
                idx: dict(part) for idx, part in enumerate(summary) if isinstance(part, Mapping)
            }
            if parts:
                self.summary = parts
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            self.arguments = [arguments]


class ResponsesAssembler:
    """Fold typed Responses events into one Responses document."""

    def __init__(
        self,
        delta_sink: DeltaSink | None = None,
        *,
        source: str = "openai-http",
    ) -> None:
        self._sink = delta_sink
        self._source = source
        self._items: dict[int, _ResponseItem] = {}
        self._by_id: dict[str, int] = {}
        self._identity: dict[str, object] = {}
        self._usage: dict[str, object] | None = None
        self._events: list[dict[str, object]] = []
        self._characters = 0
        self._error_details: dict[str, object] | None = None
        self._terminal: str | None = None
        self._terminal_response: dict[str, object] | None = None
        self._terminal_reason: str | None = None
        self.done = False

    def feed(self, frame: str, *, at: str) -> dict[str, int]:
        if frame == "[DONE]":
            return {}
        try:
            obj = json.loads(frame)
        except json.JSONDecodeError as exc:
            raise StreamProtocolError("stream_bad_json") from exc
        if not isinstance(obj, dict):
            raise StreamProtocolError("stream_not_object")
        kind = obj.get("type")
        if not isinstance(kind, str) or not kind:
            raise StreamProtocolError("stream_event_type_invalid")
        if kind == "error":
            details = provider_error_details(obj, terminal="error_event")
            self._error_details = details
            raise StreamProtocolError("stream_upstream_error", details=details)
        response = obj.get("response")
        if isinstance(response, dict):
            self._absorb_response(response)
        progress: dict[str, int] = {}
        if kind in {"response.created", "response.in_progress"}:
            return progress
        if kind in {"response.output_item.added", "response.output_item.done"}:
            self._output_item(obj, done=kind.endswith(".done"))
        elif kind in {"response.content_part.added", "response.content_part.done"}:
            self._content_part(obj)
        elif kind == "response.output_text.delta":
            self._text_event(obj, target="content", progress=progress, at=at)
        elif kind == "response.output_text.done":
            self._text_value(obj, target="content")
        elif kind in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}:
            target = "summary" if "summary" in kind else "reasoning_text"
            self._text_event(obj, target=target, progress=progress, at=at)
        elif kind in {"response.reasoning_summary_text.done", "response.reasoning_text.done"}:
            target = "summary" if "summary" in kind else "reasoning_text"
            self._text_value(obj, target=target)
        elif kind in {
            "response.reasoning_summary_part.added",
            "response.reasoning_summary_part.done",
        }:
            self._summary_part(obj)
        elif kind == "response.function_call_arguments.delta":
            self._function_delta(obj, progress=progress)
        elif kind == "response.function_call_arguments.done":
            self._function_done(obj)
        elif kind == "response.completed":
            self._terminal_event("completed", obj)
        elif kind == "response.incomplete":
            self._terminal_event("incomplete", obj)
        elif kind == "response.failed":
            self._terminal_event("failed", obj)
        elif kind in {"response.cancelled", "response.canceled"}:
            self._terminal_event("cancelled", obj)
        return progress

    def finish(self) -> dict[str, object]:
        if not self.done:
            raise StreamProtocolError("stream_missing_terminal")
        if self._terminal == "failed":
            raise StreamProtocolError("stream_upstream_error")
        if self._terminal == "incomplete":
            reason = self._terminal_reason or "incomplete"
            msg = f"stream_incomplete:{reason}"
            raise StreamProtocolError(msg)
        if self._terminal == "cancelled":
            raise StreamProtocolError("stream_cancelled")
        if self._terminal != "completed":
            raise StreamProtocolError("stream_missing_terminal")
        raw = self._completed_document()
        _validate_function_calls(raw)
        return raw

    def snapshot(self) -> StreamSnapshot:
        raw = self._document_for_snapshot()
        try:
            text, thought, calls = responses_text_and_calls(raw)
        except (TypeError, ValueError, KeyError):
            text, thought, calls = "", "", ()
        return StreamSnapshot(
            text=text,
            thought=thought,
            tool_calls=calls,
            usage=dict(self._usage) if self._usage is not None else None,
            stop_reason=self._terminal_reason or self._terminal,
            status=self._terminal,
            events=tuple(self._events),
            error_details=self._error_details,
        )

    def _absorb_response(self, response: Mapping[str, Any]) -> None:
        for key in ("id", "model", "created_at", "status"):
            if key in response:
                self._identity[key] = response[key]
        if isinstance(response.get("usage"), dict):
            self._usage = dict(response["usage"])
        output = response.get("output")
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, Mapping):
                    continue
                index = _item_output_index(item, self._by_id)
                if index is not None:
                    self._store_item(index, item)

    def _output_item(self, event: Mapping[str, Any], *, done: bool) -> None:
        index = self._output_index(event)
        item = event.get("item")
        if not isinstance(item, Mapping):
            raise StreamProtocolError("stream_output_item_invalid")
        self._store_item(index, item)
        if done:
            stored = self._items.get(index)
            if stored is not None and stored.kind == "function_call":
                _verified_function_call(stored)

    def _store_item(self, index: int, item: Mapping[str, Any]) -> None:
        current = self._items.get(index)
        if current is None:
            current = _ResponseItem(index, item)
            self._items[index] = current
        else:
            current.absorb(item)
        if current.item_id:
            self._by_id[current.item_id] = index

    def _content_part(self, event: Mapping[str, Any]) -> None:
        index = self._output_index(event)
        part = event.get("part")
        if not isinstance(part, Mapping):
            raise StreamProtocolError("stream_content_part_invalid")
        content_index = _content_index(event)
        item = self._item(index)
        existing = item.content.get(content_index, {})
        item.content[content_index] = {**existing, **dict(part)}

    def _text_event(
        self,
        event: Mapping[str, Any],
        *,
        target: str,
        progress: dict[str, int],
        at: str,
    ) -> None:
        index = self._output_index(event)
        piece = event.get("delta")
        if not isinstance(piece, str):
            raise StreamProtocolError("stream_text_invalid")
        if not piece:
            return
        item = self._item(index)
        if target != "content" and item.kind == "message":
            item.kind = "reasoning"
            item.item["type"] = "reasoning"
        content_index = _text_index(event, target)
        if target == "content":
            part = item.content.setdefault(content_index, {"type": "output_text", "text": ""})
            channel, metric = "assistant", "assistant_chars"
        elif target == "summary":
            part = item.summary.setdefault(content_index, {"type": "summary_text", "text": ""})
            channel, metric = "thought", "thought_chars"
        else:
            part = item.reasoning_text.setdefault(
                content_index, {"type": "reasoning_text", "text": ""}
            )
            channel, metric = "thought", "thought_chars"
        part["text"] = str(part.get("text") or "") + piece
        self._characters += len(piece)
        progress[metric] = progress.get(metric, 0) + len(piece)
        self._event(channel, piece, at=at)
        if self._sink is not None:
            self._sink.append(channel, piece)

    def _text_value(self, event: Mapping[str, Any], *, target: str) -> None:
        index = self._output_index(event)
        text = event.get("text")
        if not isinstance(text, str):
            raise StreamProtocolError("stream_text_invalid")
        item = self._item(index)
        if target != "content" and item.kind == "message":
            item.kind = "reasoning"
            item.item["type"] = "reasoning"
        content_index = _text_index(event, target)
        if target == "content":
            item.content[content_index] = {"type": "output_text", "text": text}
        elif target == "summary":
            item.summary[content_index] = {"type": "summary_text", "text": text}
        else:
            item.reasoning_text[content_index] = {"type": "reasoning_text", "text": text}

    def _summary_part(self, event: Mapping[str, Any]) -> None:
        index = self._output_index(event)
        part = event.get("part")
        if not isinstance(part, Mapping):
            raise StreamProtocolError("stream_content_part_invalid")
        content_index = _text_index(event, "summary")
        item = self._item(index)
        if item.kind == "message":
            item.kind = "reasoning"
            item.item["type"] = "reasoning"
        existing = item.summary.get(content_index, {})
        item.summary[content_index] = {**existing, **dict(part)}

    def _function_delta(self, event: Mapping[str, Any], *, progress: dict[str, int]) -> None:
        index = self._output_index(event)
        piece = event.get("delta")
        if not isinstance(piece, str):
            raise StreamProtocolError("stream_tool_fragment_invalid")
        if not piece:
            return
        item = self._item(index)
        if item.kind != "function_call":
            item.kind = "function_call"
            item.item["type"] = "function_call"
        item.arguments.append(piece)
        self._characters += len(piece)
        if self._characters > MAX_BUFFER:
            raise StreamProtocolError("stream_output_too_large")
        progress["tool_chars"] = progress.get("tool_chars", 0) + len(piece)
        if self._sink is not None:
            self._sink.append(
                "tool",
                piece,
                tool_index=index,
                tool_call_id=item.call_id or item.item_id or None,
            )

    def _function_done(self, event: Mapping[str, Any]) -> None:
        index = self._output_index(event)
        arguments = event.get("arguments")
        if arguments is not None and not isinstance(arguments, str):
            raise StreamProtocolError("stream_tool_fragment_invalid")
        item = self._item(index)
        if isinstance(arguments, str):
            item.arguments = [arguments]
        if isinstance(event.get("name"), str) and event["name"]:
            item.name = str(event["name"])
            item.item["name"] = item.name

    def _terminal_event(self, terminal: str, event: Mapping[str, Any]) -> None:
        response = event.get("response")
        source: Mapping[str, Any] = event
        if isinstance(response, dict):
            self._terminal_response = dict(response)
            self._absorb_response(response)
            source = response
        if terminal == "incomplete":
            details = source.get("incomplete_details")
            if isinstance(details, Mapping):
                self._terminal_reason = sanitize_code(details.get("reason"))
            if self._terminal_reason is None:
                self._terminal_reason = sanitize_code(
                    source.get("reason") or event.get("reason") or "incomplete"
                )
            self._error_details = {
                "origin": "provider_incomplete",
                "terminal": "incomplete",
                "reason": self._terminal_reason,
            }
        elif terminal == "failed":
            self._error_details = provider_error_details(source, terminal="failed")
        elif terminal == "cancelled":
            self._error_details = {"origin": "cancelled", "terminal": "cancelled"}
        self._terminal = terminal
        self.done = True

    def _item(self, index: int) -> _ResponseItem:
        item = self._items.get(index)
        if item is None:
            item = _ResponseItem(index, {"type": "message", "role": "assistant"})
            self._items[index] = item
        return item

    def _output_index(self, event: Mapping[str, Any]) -> int:
        raw = event.get("output_index")
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
        item_id = event.get("item_id")
        if isinstance(item_id, str) and item_id in self._by_id:
            return self._by_id[item_id]
        raise StreamProtocolError("stream_output_index_invalid")

    def _event(self, channel: str, text: str, *, at: str) -> None:
        self._events.append(
            {
                "kind": "text",
                "channel": channel,
                "text": text,
                "source": self._source,
                "at": at,
            }
        )
        if self._characters > MAX_BUFFER or len(self._events) > MAX_EVENTS:
            raise StreamProtocolError("stream_output_too_large")

    def _assembled_output(self) -> list[dict[str, object]]:
        output: list[dict[str, object]] = []
        for index in sorted(self._items):
            item = self._items[index]
            if item.kind == "message":
                parts = [dict(item.content[k]) for k in sorted(item.content) if item.content[k]]
                rendered = dict(item.item)
                rendered["content"] = parts
                output.append(rendered)
            elif item.kind == "reasoning":
                summary = [dict(item.summary[k]) for k in sorted(item.summary) if item.summary[k]]
                reasoning = [
                    dict(item.reasoning_text[k])
                    for k in sorted(item.reasoning_text)
                    if item.reasoning_text[k]
                ]
                rendered = dict(item.item)
                if summary:
                    rendered["summary"] = summary
                if reasoning:
                    rendered["content"] = reasoning
                output.append(rendered)
            elif item.kind == "function_call":
                rendered = dict(item.item)
                rendered.update(
                    {
                        "type": "function_call",
                        "call_id": item.call_id,
                        "name": item.name,
                        "arguments": "".join(item.arguments),
                    }
                )
                if item.item_id:
                    rendered["id"] = item.item_id
                output.append(rendered)
            else:
                output.append(dict(item.item))
        return output

    def _resolved_output(self, response: Mapping[str, Any]) -> list[Any]:
        output = response.get("output")
        assembled = self._assembled_output()
        if not isinstance(output, list) or not output:
            return assembled
        text, _thought, calls = responses_text_and_calls({"output": output})
        if not text.strip() and not calls:
            return assembled
        return output

    def _completed_document(self) -> dict[str, object]:
        response = dict(self._terminal_response) if self._terminal_response is not None else {}
        output = self._resolved_output(response)
        raw: dict[str, object] = {
            **self._identity,
            **response,
            "object": "response",
            "status": "completed",
            "output": output,
        }
        if "output_text" not in raw:
            text = _output_text(output)
            if text:
                raw["output_text"] = text
        usage = response.get("usage")
        if not isinstance(usage, dict):
            usage = self._usage
        if isinstance(usage, dict):
            raw["usage"] = dict(usage)
        return raw

    def _document_for_snapshot(self) -> dict[str, object]:
        response = dict(self._terminal_response) if self._terminal_response is not None else {}
        return {
            **self._identity,
            **response,
            "object": "response",
            "output": self._resolved_output(response),
            "status": self._terminal or "incomplete",
        }


# ---------------------------------------------------------------------------
# Chunk-level OpenAI Chat SSE folding & content-idle detection (for miniswe)
# ---------------------------------------------------------------------------


def chunk_has_choices(obj: Mapping[str, Any]) -> bool:
    choices = obj.get("choices")
    return isinstance(choices, list) and len(choices) > 0


def _nonempty_text(value: Any) -> bool:
    if isinstance(value, str):
        return value != ""
    if isinstance(value, list):
        return any(_nonempty_text(item) for item in value)
    if isinstance(value, Mapping):
        return any(
            _nonempty_text(value.get(key))
            for key in ("text", "content", "thinking", "reasoning", "value")
        )
    return False


def _tool_call_has_token(delta: Mapping[str, Any]) -> bool:
    calls = delta.get("tool_calls")
    if not isinstance(calls, list):
        return False
    for call in calls:
        if not isinstance(call, Mapping):
            continue
        ident = call.get("id")
        if isinstance(ident, str) and ident != "":
            return True
        function = call.get("function")
        if isinstance(function, Mapping) and (
            _nonempty_text(function.get("name")) or _nonempty_text(function.get("arguments"))
        ):
            return True
    return False


def chunk_resets_content_idle(obj: Mapping[str, Any]) -> bool:
    """True when a chat chunk carries content, reasoning, or a tool-call fragment."""
    choices = obj.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, Mapping):
            continue
        delta = choice.get("delta")
        if not isinstance(delta, Mapping):
            continue
        if any(
            _nonempty_text(delta.get(key))
            for key in ("content", "reasoning", "reasoning_content", "thinking")
        ):
            return True
        if _nonempty_text(delta.get("thinking_blocks")):
            return True
        fields = delta.get("provider_specific_fields")
        if isinstance(fields, Mapping) and _nonempty_text(fields.get("thinking_blocks")):
            return True
        if _tool_call_has_token(delta):
            return True
    return False


def _merge_thinking_blocks(dst: list[dict[str, object]], src: Any) -> None:
    if not isinstance(src, list):
        return
    for idx, block in enumerate(src):
        if not isinstance(block, Mapping):
            continue
        while len(dst) <= idx:
            dst.append({"type": "thinking", "thinking": ""})
        cur = dst[idx]
        if block.get("type"):
            cur["type"] = block["type"]
        piece = block.get("thinking")
        if isinstance(piece, str) and piece:
            cur["thinking"] = str(cur.get("thinking") or "") + piece
        for key, value in block.items():
            if key not in {"type", "thinking"} and key not in cur and value is not None:
                cur[key] = value


def _merge_tool_call_delta(tool_calls: dict[int, dict[str, Any]], deltas: Any) -> None:
    if not isinstance(deltas, list):
        return
    for delta in deltas:
        if not isinstance(delta, Mapping):
            continue
        try:
            index = int(delta.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        slot = tool_calls.setdefault(
            index,
            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if delta.get("id"):
            slot["id"] = delta["id"]
        if delta.get("type"):
            slot["type"] = delta["type"]
        if "caller" in delta and delta["caller"] is not None and "caller" not in slot:
            slot["caller"] = delta["caller"]
        fn = delta.get("function")
        if isinstance(fn, Mapping):
            target = slot.setdefault("function", {"name": "", "arguments": ""})
            if fn.get("name"):
                target["name"] = str(target.get("name") or "") + str(fn["name"])
            args = fn.get("arguments")
            if isinstance(args, str) and args:
                target["arguments"] = str(target.get("arguments") or "") + args


def assemble_chat_completion_from_chunks(
    chunks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Fold SSE ``chat.completion.chunk`` objects into one ``chat.completion`` dict.

    Preserves ``tool_calls``, ``reasoning_content``, ``thinking_blocks``, and
    ``provider_specific_fields`` for ``openai.types.chat.ChatCompletion``.
    """
    if not chunks:
        raise RuntimeError("chat_http_stream_empty")

    meta: dict[str, object] = {}
    role = "assistant"
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    saw_reasoning = False
    thinking_blocks: list[dict[str, object]] = []
    provider_thinking: list[dict[str, object]] = []
    provider_extra: dict[str, object] = {}
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason: str | None = None
    usage: dict[str, object] | None = None

    for chunk in chunks:
        if not isinstance(chunk, Mapping):
            continue
        for key in ("id", "created", "model", "system_fingerprint", "service_tier"):
            if key in chunk and chunk[key] is not None and key not in meta:
                meta[key] = chunk[key]
        if isinstance(chunk.get("usage"), Mapping):
            usage = dict(chunk["usage"])
        for choice in chunk.get("choices") or []:
            if not isinstance(choice, Mapping):
                continue
            fr = choice.get("finish_reason")
            if isinstance(fr, str) and fr:
                finish_reason = fr
            delta = choice.get("delta") or {}
            if not isinstance(delta, Mapping):
                continue
            if delta.get("role"):
                role = str(delta["role"])
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
            if "reasoning_content" in delta:
                saw_reasoning = True
            rpiece = delta.get("reasoning_content")
            if isinstance(rpiece, str) and rpiece:
                reasoning_parts.append(rpiece)
            if "thinking_blocks" in delta:
                _merge_thinking_blocks(thinking_blocks, delta.get("thinking_blocks"))
            _merge_tool_call_delta(tool_calls, delta.get("tool_calls"))
            psf = delta.get("provider_specific_fields")
            if isinstance(psf, Mapping):
                if "thinking_blocks" in psf:
                    _merge_thinking_blocks(provider_thinking, psf.get("thinking_blocks"))
                for key, value in psf.items():
                    if key != "thinking_blocks" and key not in provider_extra and value is not None:
                        provider_extra[key] = value

    message: dict[str, object] = {
        "role": role,
        "content": "".join(content_parts) if content_parts else "",
    }
    if reasoning_parts or saw_reasoning:
        message["reasoning_content"] = "".join(reasoning_parts)
    if thinking_blocks:
        message["thinking_blocks"] = thinking_blocks
    if provider_thinking or provider_extra:
        psf_out = dict(provider_extra)
        if provider_thinking:
            psf_out["thinking_blocks"] = provider_thinking
        message["provider_specific_fields"] = psf_out
    if tool_calls:
        cleaned: list[dict[str, object]] = []
        for idx in sorted(tool_calls):
            tc = tool_calls[idx]
            fn_raw = tc.get("function")
            fn: Mapping[str, Any] = fn_raw if isinstance(fn_raw, Mapping) else {}
            item: dict[str, object] = {
                "id": tc.get("id") or "",
                "type": tc.get("type") or "function",
                "function": {
                    "name": str(fn.get("name") or ""),
                    "arguments": str(fn.get("arguments") or ""),
                },
            }
            if "caller" in tc:
                item["caller"] = tc["caller"]
            cleaned.append(item)
        message["tool_calls"] = cleaned

    data: dict[str, object] = {
        "id": meta.get("id") or "chatcmpl-stream",
        "created": meta.get("created") or 0,
        "model": meta.get("model") or "",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop"),
                "message": message,
            }
        ],
    }
    for key in ("system_fingerprint", "service_tier"):
        if key in meta:
            data[key] = meta[key]
    if usage is not None:
        data["usage"] = usage
    return data


# ---------------------------------------------------------------------------
# Private validation helpers
# ---------------------------------------------------------------------------


def _choice_index(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StreamProtocolError("stream_choice_index_invalid")
    return value


def _content_index(event: Mapping[str, Any]) -> int:
    raw = event.get("content_index", 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise StreamProtocolError("stream_content_index_invalid")
    return raw


def _text_index(event: Mapping[str, Any], target: str) -> int:
    raw = event.get("summary_index", 0) if target == "summary" else event.get("content_index", 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise StreamProtocolError("stream_content_index_invalid")
    return raw


def _item_output_index(item: Mapping[str, Any], by_id: Mapping[str, int]) -> int | None:
    raw = item.get("output_index")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    item_id = item.get("id")
    if isinstance(item_id, str) and item_id in by_id:
        return by_id[item_id]
    return None


def _validate_finish(state: _ChatChoice) -> None:
    reason = state.finish or ""
    if reason in _FINISH_OK:
        if reason == "tool_calls" and not state.tools:
            raise StreamProtocolError("stream_missing_tool_calls")
        return
    msg = f"stream_incomplete:{sanitize_code(reason)}"
    raise StreamProtocolError(msg)


def _final_tool_calls(state: _ChatChoice) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    for index in sorted(state.tools):
        tool = state.tools[index]
        if not tool.id or not tool.name:
            raise StreamProtocolError("stream_tool_identity_missing")
        arguments = tool.arguments
        if arguments:
            try:
                parsed = json.loads(arguments)
            except json.JSONDecodeError as exc:
                raise StreamProtocolError("stream_tool_json_incomplete") from exc
            if not isinstance(parsed, dict):
                raise StreamProtocolError("stream_tool_json_not_object")
        calls.append(
            {
                "id": tool.id,
                "type": tool.call_type or "function",
                "function": {"name": tool.name, "arguments": arguments},
            }
        )
    return calls


def _partial_tool_calls(state: _ChatChoice) -> tuple[dict[str, object], ...]:
    calls: list[dict[str, object]] = []
    for index in sorted(state.tools):
        tool = state.tools[index]
        if not tool.id or not tool.name:
            continue
        try:
            parsed = json.loads(tool.arguments) if tool.arguments else {}
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        calls.append({"id": tool.id, "name": tool.name, "arguments": parsed})
    return tuple(calls)


def _verified_function_call(item: _ResponseItem) -> dict[str, str]:
    if not item.name or not (item.call_id or item.item_id):
        raise StreamProtocolError("stream_tool_identity_missing")
    arguments = "".join(item.arguments)
    if arguments:
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise StreamProtocolError("stream_tool_json_incomplete") from exc
        if not isinstance(parsed, dict):
            raise StreamProtocolError("stream_tool_json_not_object")
    rendered = {
        "type": "function_call",
        "call_id": item.call_id,
        "name": item.name,
        "arguments": arguments,
    }
    if item.item_id:
        rendered["id"] = item.item_id
    item.item.update(rendered)
    return rendered


def _validate_function_calls(raw: Mapping[str, Any]) -> None:
    output = raw.get("output")
    if not isinstance(output, list):
        return
    for item in output:
        if not isinstance(item, Mapping) or item.get("type") != "function_call":
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise StreamProtocolError("stream_tool_identity_missing")
        arguments = item.get("arguments")
        if arguments is None:
            arguments = ""
        if not isinstance(arguments, str):
            raise StreamProtocolError("stream_tool_fragment_invalid")
        if arguments:
            try:
                parsed = json.loads(arguments)
            except json.JSONDecodeError as exc:
                raise StreamProtocolError("stream_tool_json_incomplete") from exc
            if not isinstance(parsed, dict):
                raise StreamProtocolError("stream_tool_json_not_object")


def _output_text(output: Sequence[Mapping[str, Any]]) -> str:
    parts: list[str] = []
    for item in output:
        if item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if (
                isinstance(part, Mapping)
                and part.get("type") in {"output_text", "text"}
                and isinstance(part.get("text"), str)
            ):
                parts.append(part["text"])
    return "".join(parts)


__all__ = [
    "ChatAssembler",
    "ResponsesAssembler",
    "assemble_chat_completion_from_chunks",
    "build_openai_chat_payload",
    "chat_text_and_calls",
    "chunk_has_choices",
    "chunk_resets_content_idle",
    "normalize_openai_tools",
    "parse_tool_calls",
    "responses_input_from_messages",
    "responses_text_and_calls",
    "responses_tools",
    "sanitize_responses_input",
]
