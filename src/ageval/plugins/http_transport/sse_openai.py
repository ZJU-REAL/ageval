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
_TARGET_SPEC = {
    "content": ("output_text", "assistant", "assistant_chars", "content_index"),
    "summary": ("summary_text", "thought", "thought_chars", "summary_index"),
    "reasoning_text": ("reasoning_text", "thought", "thought_chars", "content_index"),
}
_TERMINAL_EVENTS = frozenset(
    {
        "response.completed",
        "response.incomplete",
        "response.failed",
        "response.cancelled",
        "response.canceled",
    }
)


# ---------------------------------------------------------------------------
# Shared wire parsing, validation, and assembler base (also used by sse_anthropic)
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def unwrap_fn(item: Mapping[str, Any]) -> Mapping[str, Any]:
    fn = item.get("function")
    return fn if isinstance(fn, Mapping) else item


def parse_json_object(raw: Any) -> dict[str, object]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def parse_frame_dict(frame: str, *, not_object_err: str = "stream_not_object") -> dict[str, Any]:
    try:
        obj = json.loads(frame)
    except json.JSONDecodeError as exc:
        raise StreamProtocolError("stream_bad_json") from exc
    if not isinstance(obj, dict):
        raise StreamProtocolError(not_object_err)
    return obj


def require_index(value: Any, err: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StreamProtocolError(err)
    return value


def validate_tool_json(
    arguments: str, *, not_object_err: str = "stream_tool_json_not_object"
) -> dict[str, object]:
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError as exc:
        raise StreamProtocolError("stream_tool_json_incomplete") from exc
    if not isinstance(parsed, dict):
        raise StreamProtocolError(not_object_err)
    return parsed


def _part_texts(items: Any, *, types: frozenset[str] | None = None) -> list[str]:
    return [
        p["text"]
        for p in _as_list(items)
        if isinstance(p, Mapping)
        and isinstance(p.get("text"), str)
        and (types is None or p.get("type") in types)
    ]


class BaseStreamAssembler:
    """Shared state and bounded text-event emission for SSE StreamConsumers."""

    def __init__(self, delta_sink: DeltaSink | None = None, *, source: str) -> None:
        self._sink = delta_sink
        self._source = source
        self.identity: dict[str, object] = {}
        self.events: list[dict[str, str]] = []
        self.characters = 0
        self.error_details: dict[str, object] | None = None
        self.done = False

    def _check_bounds(self) -> None:
        if self.characters > MAX_BUFFER or len(self.events) > MAX_EVENTS:
            raise StreamProtocolError("stream_output_too_large")

    def _emit_text(
        self,
        channel: str,
        text: str,
        *,
        at: str,
        progress: dict[str, int],
        metric: str,
        record: bool = True,
    ) -> None:
        self.characters += len(text)
        progress[metric] = progress.get(metric, 0) + len(text)
        if record:
            self.events.append(
                {"kind": "text", "channel": channel, "text": text, "source": self._source, "at": at}
            )
            if self._sink is not None:
                self._sink.append(channel, text)

    def _fail_upstream(self, obj: Mapping[str, Any]) -> None:
        self.error_details = provider_error_details(obj, terminal="error_event")
        raise StreamProtocolError("stream_upstream_error", details=self.error_details)


# ---------------------------------------------------------------------------
# Tool & message wire conversion
# ---------------------------------------------------------------------------


def _fn_spec(fn: Mapping[str, Any], *, flat: bool = False) -> dict[str, object]:
    spec: dict[str, object] = {"name": str(fn["name"])}
    if flat:
        spec["type"] = "function"
    if fn.get("description"):
        spec["description"] = fn["description"]
    if isinstance(fn.get("parameters"), Mapping):
        spec["parameters"] = dict(fn["parameters"])
    return spec


def build_openai_chat_payload(
    *,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    extra_body: Mapping[str, Any] | None = None,
    stream: bool = True,
) -> dict[str, object]:
    payload: dict[str, object] = {"model": model, "messages": messages}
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
    if not isinstance(tools, Sequence) or isinstance(tools, (str, bytes)):
        return []
    out: list[dict[str, object]] = []
    for item in tools:
        if not isinstance(item, Mapping):
            continue
        if item.get("type") == "function" and isinstance(item.get("function"), Mapping):
            out.append(dict(item))
        elif item.get("name"):
            out.append({"type": "function", "function": _fn_spec(item)})
        elif isinstance(fn := item.get("function"), Mapping) and fn.get("name"):
            out.append({"type": "function", "function": dict(fn)})
    return out


def responses_tools(catalog: Sequence[Mapping[str, Any]]) -> list[dict[str, object]]:
    return [
        _fn_spec(fn, flat=True)
        for row in catalog
        if isinstance(fn := row.get("function"), Mapping) and fn.get("name")
    ]


def _responses_function_calls(raw: Any) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for call in _as_list(raw):
        if not isinstance(call, Mapping) or not (name := str(unwrap_fn(call).get("name") or "")):
            continue
        args = unwrap_fn(call).get("arguments")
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
    rows = (
        [dict(item) for item in messages if isinstance(item, Mapping)]
        if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes))
        else []
    )
    if not rows:
        return prompt
    items: list[dict[str, object]] = []
    for item in rows:
        role = str(item.get("role") or "user")
        content = item.get("content")
        text = (
            ""
            if content is None
            else (content if isinstance(content, str) else json.dumps(content, ensure_ascii=False))
        )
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
    if not isinstance(input_items, list):
        return input_items
    drop = frozenset({"id", "phase", "status"})
    return [
        {k: v for k, v in item.items() if k not in drop and v is not None}
        if isinstance(item, dict)
        else item
        for item in input_items
    ]


# ---------------------------------------------------------------------------
# Non-stream / assembled payload projection
# ---------------------------------------------------------------------------


def chat_text_and_calls(
    raw: Mapping[str, Any], *, fallback_dump: bool = True
) -> tuple[str, str, tuple[dict[str, object], ...]]:
    message: Mapping[str, Any] = {}
    try:
        if isinstance(found := raw["choices"][0]["message"], Mapping):
            message = found
    except (KeyError, IndexError, TypeError):
        pass
    text = message.get("content") if isinstance(message.get("content"), str) else ""
    if fallback_dump and not text and not message:
        text = json.dumps(raw)[:4000]
    thought = next(
        (
            v
            for k in ("reasoning_content", "reasoning")
            if isinstance(v := message.get(k), str) and v.strip()
        ),
        "",
    )
    calls: list[dict[str, object]] = []
    for item in _as_list(message.get("tool_calls")):
        if not isinstance(item, Mapping):
            continue
        fn = unwrap_fn(item)
        if not (name := str(fn.get("name") or item.get("name") or "")):
            continue
        raw_args = fn.get("arguments") if "arguments" in fn else item.get("arguments")
        cid = str(item.get("id") or "") or f"call_{len(calls) + 1}"
        calls.append({"id": cid, "name": name, "arguments": parse_json_object(raw_args)})
    return text or "", thought, tuple(calls)


def responses_text_and_calls(
    raw: Mapping[str, Any],
) -> tuple[str, str, tuple[dict[str, object], ...]]:
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[dict[str, object]] = []
    for item in _as_list(raw.get("output")):
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("type") or "")
        if kind == "reasoning":
            before = len(thoughts)
            if isinstance(item.get("summary"), list):
                thoughts.extend(_part_texts(item.get("summary")))
            elif isinstance(item.get("content"), str):
                thoughts.append(item["content"])
            if len(thoughts) == before:
                thoughts.extend(_part_texts(item.get("content")))
        elif kind == "function_call":
            if name := str(item.get("name") or ""):
                cid = str(item.get("call_id") or item.get("id") or "") or f"call_{len(calls) + 1}"
                calls.append(
                    {"id": cid, "name": name, "arguments": parse_json_object(item.get("arguments"))}
                )
        elif isinstance(content := item.get("content"), list):
            texts.extend(_part_texts(content, types=frozenset({"output_text", "text"})))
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


class ChatAssembler(BaseStreamAssembler):
    """Fold ``chat.completion.chunk`` frames into one Chat Completions body."""

    def __init__(self, delta_sink: DeltaSink | None = None, *, source: str = "openai-http") -> None:
        super().__init__(delta_sink, source=source)
        self._choices: dict[int, _ChatChoice] = {}
        self._usage: dict[str, object] | None = None

    def feed(self, frame: str, *, at: str) -> dict[str, int]:
        if frame == "[DONE]":
            self.done = True
            return {}
        obj = parse_frame_dict(frame)
        if obj.get("error") is not None:
            self._fail_upstream(obj)
        for key in ("id", "model", "created", "system_fingerprint"):
            if key in obj:
                self.identity[key] = obj[key]
        if isinstance(usage := obj.get("usage"), dict):
            self._usage = dict(usage)
        choices = obj.get("choices", [])
        if not isinstance(choices, list):
            raise StreamProtocolError("stream_choices_invalid")
        progress: dict[str, int] = {}
        for choice in choices:
            if not isinstance(choice, dict):
                raise StreamProtocolError("stream_choice_invalid")
            index = require_index(choice.get("index", 0), "stream_choice_index_invalid")
            state = self._choices.setdefault(index, _ChatChoice())
            delta = {} if choice.get("delta") is None else choice.get("delta")
            if not isinstance(delta, dict):
                raise StreamProtocolError("stream_delta_invalid")
            for key, ch, target, metric in (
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
                self._emit_text(
                    ch, part, at=at, progress=progress, metric=metric, record=index == 0
                )
            self._tool_delta(state, delta, index=index, progress=progress)
            if (reason := choice.get("finish_reason")) is not None:
                if not isinstance(reason, str):
                    raise StreamProtocolError("stream_finish_invalid")
                state.finish = reason
        self._check_bounds()
        return progress

    def _tool_delta(
        self, state: _ChatChoice, delta: Mapping[str, Any], *, index: int, progress: dict[str, int]
    ) -> None:
        calls = delta.get("tool_calls", [])
        if calls is None:
            return
        if not isinstance(calls, list):
            raise StreamProtocolError("stream_tools_invalid")
        for call in calls:
            if not isinstance(call, Mapping):
                raise StreamProtocolError("stream_tool_invalid")
            tidx = require_index(call.get("index"), "stream_tool_index_invalid")
            tool = state.tools.setdefault(tidx, _ChatTool())
            if isinstance(pid := call.get("id"), str) and pid and not tool.id:
                tool.id = pid
            if isinstance(ptype := call.get("type"), str) and ptype:
                tool.call_type = ptype
            if (fn := call.get("function")) is None:
                continue
            if not isinstance(fn, Mapping):
                raise StreamProtocolError("stream_tool_function_invalid")
            for field_name in ("name", "arguments"):
                if (val := fn.get(field_name)) is None:
                    continue
                if not isinstance(val, str):
                    raise StreamProtocolError("stream_tool_fragment_invalid")
                if field_name == "name":
                    tool.name += val
                else:
                    tool.arguments += val
                    self.characters += len(val)
                    progress["tool_chars"] = progress.get("tool_chars", 0) + len(val)
                    if index == 0 and self._sink is not None:
                        self._sink.append(
                            "tool", val, tool_index=tidx, tool_call_id=tool.id or None
                        )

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
                    code = sanitize_code(state.finish)
                    self.error_details = {
                        "origin": "provider_incomplete",
                        "terminal": "chat_finish",
                        "stop_reason": code,
                    }
                    msg = f"stream_incomplete:{code}"
                    raise StreamProtocolError(msg)
                if state.finish == "tool_calls" and not state.tools:
                    raise StreamProtocolError("stream_missing_tool_calls")
            calls: list[dict[str, object]] = []
            for tidx in sorted(state.tools):
                tool = state.tools[tidx]
                if not tool.id or not tool.name:
                    raise StreamProtocolError("stream_tool_identity_missing")
                if tool.arguments:
                    validate_tool_json(tool.arguments)
                calls.append(
                    {
                        "id": tool.id,
                        "type": tool.call_type or "function",
                        "function": {"name": tool.name, "arguments": tool.arguments},
                    }
                )
            content = "".join(state.content)
            msg_doc: dict[str, object] = {
                "role": "assistant",
                "content": content if content or not calls else None,
            }
            if thought := "".join(state.thought):
                msg_doc["reasoning_content"] = thought
            if calls:
                msg_doc["tool_calls"] = calls
            rendered.append({"index": index, "message": msg_doc, "finish_reason": state.finish})
        raw: dict[str, object] = {**self.identity, "object": "chat.completion", "choices": rendered}
        if self._usage is not None:
            raw["usage"] = dict(self._usage)
        return raw

    def snapshot(self) -> StreamSnapshot:
        state = self._choices.get(0)
        if state is None:
            return StreamSnapshot(status="incomplete", error_details=self.error_details)
        partial: list[dict[str, object]] = []
        for idx in sorted(state.tools):
            tool = state.tools[idx]
            if not tool.id or not tool.name:
                continue
            try:
                parsed = json.loads(tool.arguments) if tool.arguments else {}
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                partial.append({"id": tool.id, "name": tool.name, "arguments": parsed})
        return StreamSnapshot(
            text="".join(state.content),
            thought="".join(state.thought),
            tool_calls=tuple(partial),
            usage=dict(self._usage) if self._usage is not None else None,
            stop_reason=state.finish,
            status="incomplete",
            events=tuple(dict(e) for e in self.events),
            error_details=self.error_details,
        )


@dataclass
class _ResponseItem:
    index: int
    item: dict[str, object]
    kind: str = ""
    parts: dict[str, dict[int, dict[str, object]]] = field(default_factory=dict)
    arguments: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.absorb(self.item)

    def absorb(self, item: Mapping[str, Any]) -> None:
        if kind := str(item.get("type") or self.kind):
            self.kind = kind
            self.item["type"] = kind
        for key in ("id", "call_id", "name", "role", "status"):
            if isinstance(val := item.get(key), str) and val:
                self.item[key] = val
        for attr in ("content", "summary"):
            raw = item.get(attr)
            if isinstance(raw, list) and (
                found := {i: dict(p) for i, p in enumerate(raw) if isinstance(p, Mapping)}
            ):
                self.parts[attr] = found
        if isinstance(arguments := item.get("arguments"), str):
            self.arguments = [arguments]


class ResponsesAssembler(BaseStreamAssembler):
    """Fold typed Responses events into one Responses document."""

    def __init__(self, delta_sink: DeltaSink | None = None, *, source: str = "openai-http") -> None:
        super().__init__(delta_sink, source=source)
        self._items: dict[int, _ResponseItem] = {}
        self._by_id: dict[str, int] = {}
        self._usage: dict[str, object] | None = None
        self._terminal: str | None = None
        self._terminal_response: dict[str, object] | None = None
        self._terminal_reason: str | None = None

    def feed(self, frame: str, *, at: str) -> dict[str, int]:
        if frame == "[DONE]":
            return {}
        obj = parse_frame_dict(frame)
        kind = obj.get("type")
        if not isinstance(kind, str) or not kind:
            raise StreamProtocolError("stream_event_type_invalid")
        if kind == "error":
            self._fail_upstream(obj)
        if isinstance(response := obj.get("response"), dict):
            self._absorb_response(response)
        progress: dict[str, int] = {}
        if kind in {"response.output_item.added", "response.output_item.done"}:
            self._output_item(obj, done=kind.endswith(".done"))
        elif kind.startswith(("response.content_part.", "response.reasoning_summary_part.")):
            self._merge_part(obj, "summary" if "summary" in kind else "content")
        elif kind.endswith((".delta", ".done")) and "text" in kind:
            target = (
                "content"
                if "output_text" in kind
                else ("summary" if "summary" in kind else "reasoning_text")
            )
            if kind.endswith(".delta"):
                self._text_event(obj, target=target, progress=progress, at=at)
            else:
                text = obj.get("text")
                if not isinstance(text, str):
                    raise StreamProtocolError("stream_text_invalid")
                bucket, idx, part_type, *_ = self._target_bucket(obj, target)
                bucket[idx] = {"type": part_type, "text": text}
        elif kind == "response.function_call_arguments.delta":
            self._function_delta(obj, progress=progress)
        elif kind == "response.function_call_arguments.done":
            self._function_done(obj)
        elif kind in _TERMINAL_EVENTS:
            self._terminal_event("cancelled" if "cancel" in kind else kind.rsplit(".", 1)[1], obj)
        return progress

    def finish(self) -> dict[str, object]:
        if not self.done or self._terminal not in {
            "completed",
            "failed",
            "incomplete",
            "cancelled",
        }:
            raise StreamProtocolError("stream_missing_terminal")
        if self._terminal == "failed":
            raise StreamProtocolError("stream_upstream_error")
        if self._terminal == "incomplete":
            msg = f"stream_incomplete:{self._terminal_reason or 'incomplete'}"
            raise StreamProtocolError(msg)
        if self._terminal == "cancelled":
            raise StreamProtocolError("stream_cancelled")
        raw = self._build_document(completed=True)
        for item in _as_list(raw.get("output")):
            if not isinstance(item, Mapping) or item.get("type") != "function_call":
                continue
            if not isinstance(item.get("name"), str) or not item["name"]:
                raise StreamProtocolError("stream_tool_identity_missing")
            args = "" if item.get("arguments") is None else item["arguments"]
            if not isinstance(args, str):
                raise StreamProtocolError("stream_tool_fragment_invalid")
            if args:
                validate_tool_json(args)
        return raw

    def snapshot(self) -> StreamSnapshot:
        try:
            text, thought, calls = responses_text_and_calls(self._build_document(completed=False))
        except (TypeError, ValueError, KeyError):
            text, thought, calls = "", "", ()
        return StreamSnapshot(
            text=text,
            thought=thought,
            tool_calls=calls,
            usage=dict(self._usage) if self._usage is not None else None,
            stop_reason=self._terminal_reason or self._terminal,
            status=self._terminal,
            events=tuple(dict(e) for e in self.events),
            error_details=self.error_details,
        )

    def _absorb_response(self, response: Mapping[str, Any]) -> None:
        for key in ("id", "model", "created_at", "status"):
            if key in response:
                self.identity[key] = response[key]
        if isinstance(response.get("usage"), dict):
            self._usage = dict(response["usage"])
        for item in _as_list(response.get("output")):
            if not isinstance(item, Mapping):
                continue
            raw_idx = item.get("output_index")
            idx = (
                raw_idx
                if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and raw_idx >= 0
                else (self._by_id.get(iid) if isinstance(iid := item.get("id"), str) else None)
            )
            if idx is not None:
                self._store_item(idx, item)

    def _output_item(self, event: Mapping[str, Any], *, done: bool) -> None:
        index = self._output_index(event)
        if not isinstance(item := event.get("item"), Mapping):
            raise StreamProtocolError("stream_output_item_invalid")
        self._store_item(index, item)
        if (
            done
            and (stored := self._items.get(index)) is not None
            and stored.kind == "function_call"
        ):
            name, call_id, item_id = (
                str(stored.item.get(k) or "") for k in ("name", "call_id", "id")
            )
            if not name or not (call_id or item_id):
                raise StreamProtocolError("stream_tool_identity_missing")
            arguments = "".join(stored.arguments)
            if arguments:
                validate_tool_json(arguments)
            stored.item.update(
                {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
            )
            if item_id:
                stored.item["id"] = item_id

    def _store_item(self, index: int, item: Mapping[str, Any]) -> None:
        if (current := self._items.get(index)) is None:
            current = _ResponseItem(index, dict(item))
            self._items[index] = current
        else:
            current.absorb(item)
        if item_id := str(current.item.get("id") or ""):
            self._by_id[item_id] = index

    def _target_bucket(
        self, event: Mapping[str, Any], target: str
    ) -> tuple[dict[int, dict[str, object]], int, str, str, str]:
        part_type, channel, metric, idx_key = _TARGET_SPEC[target]
        item = self._item(self._output_index(event))
        if target != "content" and item.kind == "message":
            item.kind = "reasoning"
            item.item["type"] = "reasoning"
        cidx = require_index(event.get(idx_key, 0), "stream_content_index_invalid")
        return item.parts.setdefault(target, {}), cidx, part_type, channel, metric

    def _merge_part(self, event: Mapping[str, Any], target: str) -> None:
        if not isinstance(part := event.get("part"), Mapping):
            raise StreamProtocolError("stream_content_part_invalid")
        bucket, idx, *_ = self._target_bucket(event, target)
        bucket[idx] = {**bucket.get(idx, {}), **dict(part)}

    def _text_event(
        self, event: Mapping[str, Any], *, target: str, progress: dict[str, int], at: str
    ) -> None:
        piece = event.get("delta")
        if not isinstance(piece, str):
            raise StreamProtocolError("stream_text_invalid")
        if not piece:
            return
        bucket, idx, part_type, channel, metric = self._target_bucket(event, target)
        part = bucket.setdefault(idx, {"type": part_type, "text": ""})
        part["text"] = str(part.get("text") or "") + piece
        self._emit_text(channel, piece, at=at, progress=progress, metric=metric)
        self._check_bounds()

    def _function_delta(self, event: Mapping[str, Any], *, progress: dict[str, int]) -> None:
        index = self._output_index(event)
        piece = event.get("delta")
        if not isinstance(piece, str):
            raise StreamProtocolError("stream_tool_fragment_invalid")
        if not piece:
            return
        item = self._item(index)
        item.kind = "function_call"
        item.item["type"] = "function_call"
        item.arguments.append(piece)
        self.characters += len(piece)
        self._check_bounds()
        progress["tool_chars"] = progress.get("tool_chars", 0) + len(piece)
        if self._sink is not None:
            cid = str(item.item.get("call_id") or item.item.get("id") or "") or None
            self._sink.append("tool", piece, tool_index=index, tool_call_id=cid)

    def _function_done(self, event: Mapping[str, Any]) -> None:
        item = self._item(self._output_index(event))
        arguments = event.get("arguments")
        if arguments is not None and not isinstance(arguments, str):
            raise StreamProtocolError("stream_tool_fragment_invalid")
        if isinstance(arguments, str):
            item.arguments = [arguments]
        if isinstance(name := event.get("name"), str) and name:
            item.item["name"] = name

    def _terminal_event(self, terminal: str, event: Mapping[str, Any]) -> None:
        source: Mapping[str, Any] = event
        if isinstance(response := event.get("response"), dict):
            self._terminal_response = dict(response)
            self._absorb_response(response)
            source = response
        if terminal == "incomplete":
            details = source.get("incomplete_details")
            reason = details.get("reason") if isinstance(details, Mapping) else None
            self._terminal_reason = sanitize_code(
                reason or source.get("reason") or event.get("reason") or "incomplete"
            )
            self.error_details = {
                "origin": "provider_incomplete",
                "terminal": "incomplete",
                "reason": self._terminal_reason,
            }
        elif terminal == "failed":
            self.error_details = provider_error_details(source, terminal="failed")
        elif terminal == "cancelled":
            self.error_details = {"origin": "cancelled", "terminal": "cancelled"}
        self._terminal = terminal
        self.done = True

    def _item(self, index: int) -> _ResponseItem:
        if (item := self._items.get(index)) is None:
            item = _ResponseItem(index, {"type": "message", "role": "assistant"})
            self._items[index] = item
        return item

    def _output_index(self, event: Mapping[str, Any]) -> int:
        raw = event.get("output_index")
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
        if isinstance(item_id := event.get("item_id"), str) and item_id in self._by_id:
            return self._by_id[item_id]
        raise StreamProtocolError("stream_output_index_invalid")

    def _assembled_output(self) -> list[dict[str, object]]:
        def _ordered(bucket: dict[int, dict[str, object]] | None) -> list[dict[str, object]]:
            return [dict(bucket[k]) for k in sorted(bucket) if bucket[k]] if bucket else []

        output: list[dict[str, object]] = []
        for idx in sorted(self._items):
            item = self._items[idx]
            rendered = dict(item.item)
            if item.kind == "message":
                rendered["content"] = _ordered(item.parts.get("content"))
            elif item.kind == "reasoning":
                if summary := _ordered(item.parts.get("summary")):
                    rendered["summary"] = summary
                if reasoning := _ordered(item.parts.get("reasoning_text")):
                    rendered["content"] = reasoning
            elif item.kind == "function_call":
                rendered.update(
                    {
                        "type": "function_call",
                        "call_id": str(item.item.get("call_id") or ""),
                        "name": str(item.item.get("name") or ""),
                        "arguments": "".join(item.arguments),
                    }
                )
            output.append(rendered)
        return output

    def _build_document(self, *, completed: bool) -> dict[str, object]:
        response = dict(self._terminal_response) if self._terminal_response is not None else {}
        output = response.get("output")
        assembled = self._assembled_output()
        if not isinstance(output, list) or not output:
            resolved: list[Any] = assembled
        else:
            text, _, calls = responses_text_and_calls({"output": output})
            resolved = output if (text.strip() or calls) else assembled
        raw: dict[str, object] = {
            **self.identity,
            **response,
            "object": "response",
            "output": resolved,
            "status": "completed" if completed else (self._terminal or "incomplete"),
        }
        if completed:
            if "output_text" not in raw:
                msg_types = frozenset({"output_text", "text"})
                parts = [
                    t
                    for item in resolved
                    if isinstance(item, Mapping) and item.get("type") == "message"
                    for t in _part_texts(item.get("content"), types=msg_types)
                ]
                if parts:
                    raw["output_text"] = "".join(parts)
            usage = (
                response.get("usage") if isinstance(response.get("usage"), dict) else self._usage
            )
            if isinstance(usage, dict):
                raw["usage"] = dict(usage)
        return raw


# ---------------------------------------------------------------------------
# Chunk-level OpenAI Chat SSE folding & content-idle detection (for miniswe)
# ---------------------------------------------------------------------------


def _nonempty_text(value: Any) -> bool:
    if isinstance(value, str):
        return value != ""
    if isinstance(value, list):
        return any(_nonempty_text(item) for item in value)
    if isinstance(value, Mapping):
        return any(
            _nonempty_text(value.get(k))
            for k in ("text", "content", "thinking", "reasoning", "value")
        )
    return False


def chunk_resets_content_idle(obj: Mapping[str, Any]) -> bool:
    """True when a chat chunk carries content, reasoning, or a tool-call fragment."""
    for choice in _as_list(obj.get("choices")):
        if not isinstance(choice, Mapping) or not isinstance(delta := choice.get("delta"), Mapping):
            continue
        if any(
            _nonempty_text(delta.get(k))
            for k in ("content", "reasoning", "reasoning_content", "thinking", "thinking_blocks")
        ):
            return True
        psf = delta.get("provider_specific_fields")
        if isinstance(psf, Mapping) and _nonempty_text(psf.get("thinking_blocks")):
            return True
        for call in _as_list(delta.get("tool_calls")):
            if not isinstance(call, Mapping):
                continue
            if isinstance(call.get("id"), str) and call["id"]:
                return True
            fn = call.get("function")
            if isinstance(fn, Mapping) and (
                _nonempty_text(fn.get("name")) or _nonempty_text(fn.get("arguments"))
            ):
                return True
    return False


def _merge_thinking_blocks(dst: list[dict[str, object]], src: Any) -> None:
    for idx, block in enumerate(_as_list(src)):
        if not isinstance(block, Mapping):
            continue
        while len(dst) <= idx:
            dst.append({"type": "thinking", "thinking": ""})
        cur = dst[idx]
        if block.get("type"):
            cur["type"] = block["type"]
        if isinstance(piece := block.get("thinking"), str) and piece:
            cur["thinking"] = str(cur.get("thinking") or "") + piece
        for k, v in block.items():
            if k not in {"type", "thinking"} and k not in cur and v is not None:
                cur[k] = v


def assemble_chat_completion_from_chunks(chunks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fold SSE ``chat.completion.chunk`` objects into one ``chat.completion`` dict."""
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
    tool_calls: dict[int, dict[str, object]] = {}
    finish_reason: str | None = None
    usage: dict[str, object] | None = None

    for chunk in chunks:
        if not isinstance(chunk, Mapping):
            continue
        for key in ("id", "created", "model", "system_fingerprint", "service_tier"):
            if chunk.get(key) is not None and key not in meta:
                meta[key] = chunk[key]
        if isinstance(chunk.get("usage"), Mapping):
            usage = dict(chunk["usage"])
        for choice in _as_list(chunk.get("choices")):
            if not isinstance(choice, Mapping):
                continue
            if isinstance(fr := choice.get("finish_reason"), str) and fr:
                finish_reason = fr
            if not isinstance(delta := choice.get("delta"), Mapping):
                continue
            if delta.get("role"):
                role = str(delta["role"])
            if isinstance(piece := delta.get("content"), str) and piece:
                content_parts.append(piece)
            if "reasoning_content" in delta:
                saw_reasoning = True
            if isinstance(rpiece := delta.get("reasoning_content"), str) and rpiece:
                reasoning_parts.append(rpiece)
            if "thinking_blocks" in delta:
                _merge_thinking_blocks(thinking_blocks, delta.get("thinking_blocks"))
            for tc_delta in _as_list(delta.get("tool_calls")):
                if not isinstance(tc_delta, Mapping):
                    continue
                try:
                    idx = int(tc_delta.get("index", 0))
                except (TypeError, ValueError):
                    idx = 0
                slot = tool_calls.setdefault(
                    idx, {"id": None, "type": "function", "function": {"name": "", "arguments": ""}}
                )
                for k in ("id", "type"):
                    if tc_delta.get(k):
                        slot[k] = tc_delta[k]
                if tc_delta.get("caller") is not None and "caller" not in slot:
                    slot["caller"] = tc_delta["caller"]
                if isinstance(fn := tc_delta.get("function"), Mapping):
                    target = slot["function"]
                    assert isinstance(target, dict)
                    if fn.get("name"):
                        target["name"] = str(target.get("name") or "") + str(fn["name"])
                    if isinstance(args := fn.get("arguments"), str) and args:
                        target["arguments"] = str(target.get("arguments") or "") + args
            if isinstance(psf := delta.get("provider_specific_fields"), Mapping):
                if "thinking_blocks" in psf:
                    _merge_thinking_blocks(provider_thinking, psf.get("thinking_blocks"))
                for k, v in psf.items():
                    if k != "thinking_blocks" and k not in provider_extra and v is not None:
                        provider_extra[k] = v

    message: dict[str, object] = {"role": role, "content": "".join(content_parts)}
    if reasoning_parts or saw_reasoning:
        message["reasoning_content"] = "".join(reasoning_parts)
    if thinking_blocks:
        message["thinking_blocks"] = thinking_blocks
    if provider_thinking or provider_extra:
        message["provider_specific_fields"] = {
            **provider_extra,
            **({"thinking_blocks": provider_thinking} if provider_thinking else {}),
        }
    if tool_calls:
        cleaned: list[dict[str, object]] = []
        for idx in sorted(tool_calls):
            tc = tool_calls[idx]
            fn_raw = tc.get("function")
            fn_map: Mapping[str, Any] = fn_raw if isinstance(fn_raw, Mapping) else {}
            item: dict[str, object] = {
                "id": tc.get("id") or "",
                "type": tc.get("type") or "function",
                "function": {
                    "name": str(fn_map.get("name") or ""),
                    "arguments": str(fn_map.get("arguments") or ""),
                },
            }
            if "caller" in tc:
                item["caller"] = tc["caller"]
            cleaned.append(item)
        message["tool_calls"] = cleaned

    data: dict[str, Any] = {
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
