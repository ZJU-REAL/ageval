"""Shared Anthropic Messages wire helpers: SSE assembly, adaptive thinking, and translation."""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, NotRequired, TypedDict, cast

from ageval.evidence.redaction import redact_text
from ageval.model.errors import TransportStall
from ageval.plugins.http_transport.errors import StreamProtocolError, raise_protocol_error
from ageval.plugins.http_transport.sse import MAX_BUFFER, MAX_EVENTS
from ageval.plugins.http_transport.sse_openai import normalize_openai_tools
from ageval.plugins.http_transport.stall_watch import StreamSnapshot

_SUPPORTED_BLOCKS = frozenset({"text", "thinking", "redacted_thinking", "tool_use"})
_VALID_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "tool_use"})


class StreamCounts(TypedDict):
    assistant_chars: int
    thought_chars: int
    tool_chars: int


class TextEvent(TypedDict):
    kind: Literal["text"]
    channel: Literal["assistant", "thought"]
    text: str
    source: str
    at: str


class ContentBlock(TypedDict, total=False):
    """One provider content block. Unknown opaque keys are preserved verbatim."""

    type: str
    text: str
    thinking: str
    signature: str
    data: str
    id: str
    name: str
    input: dict[str, object]


class MessageIdentity(TypedDict, total=False):
    id: str
    model: str
    role: str
    type: str


class MessagesResponse(MessageIdentity):
    content: list[ContentBlock]
    stop_reason: str
    stop_sequence: str | None
    usage: NotRequired[dict[str, object]]


# ---------------------------------------------------------------------------
# Tool / message / thinking conversion
# ---------------------------------------------------------------------------


def anthropic_tools(
    tools: Sequence[Mapping[str, Any]] | None,
    *,
    include_empty_description: bool = False,
) -> list[dict[str, object]]:
    """OpenAI ``tools=`` catalog -> Anthropic ``tools[].input_schema``."""
    out: list[dict[str, object]] = []
    for item in normalize_openai_tools(tools):
        fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
        if not isinstance(fn, Mapping):
            continue
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        schema = fn.get("parameters")
        input_schema: dict[str, object] = (
            dict(cast(Mapping[str, object], schema))
            if isinstance(schema, Mapping)
            else {"type": "object", "properties": {}}
        )
        row: dict[str, object] = {"name": name, "input_schema": input_schema}
        desc = fn.get("description")
        if isinstance(desc, str) and desc.strip():
            row["description"] = desc
        elif include_empty_description:
            row["description"] = str(desc or "")
        out.append(row)
    return out


_MESSAGES_PASSTHROUGH = frozenset({"temperature", "top_p", "top_k", "stop_sequences", "metadata"})


def build_anthropic_messages_payload(
    *,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    extra_body: Mapping[str, Any] | None = None,
    stream: bool = False,
    prompt_cache: bool = True,
) -> dict[str, Any]:
    """Build an Anthropic Messages JSON payload with adaptive thinking and cache breakpoints."""
    body_opts = dict(extra_body or {})
    effort = body_opts.pop("reasoning_effort", None)
    body_opts.pop("timeout", None)
    system, turns = convert_messages_to_anthropic(
        messages, use_cache=prompt_cache, merge_consecutive=True
    )
    max_tokens = body_opts.get("max_tokens")
    payload: dict[str, Any] = {
        "model": model,
        "messages": turns,
        "max_tokens": max_tokens if isinstance(max_tokens, int) and max_tokens > 0 else 8192,
    }
    if system:
        payload["system"] = system
    if isinstance(tools, list) and tools:
        wire_tools = anthropic_tools(tools, include_empty_description=True)
        if wire_tools:
            payload["tools"] = wire_tools
    apply_adaptive_thinking(payload, effort)
    for key, value in body_opts.items():
        if key in _MESSAGES_PASSTHROUGH or key.startswith("anthropic_"):
            payload[key] = value
    if stream:
        payload["stream"] = True
    return payload


def apply_adaptive_thinking(payload: dict[str, Any], effort: Any) -> None:
    """Attach Anthropic adaptive thinking + ``output_config.effort`` when effort is active."""
    if not isinstance(effort, str):
        return
    tier = effort.strip().lower()
    if tier and tier != "none":
        payload["thinking"] = {"type": "adaptive"}
        payload["output_config"] = {"effort": tier}


def _text_from_content(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, Mapping) and item.get("type") in (None, "text"):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return ""


def _text_blocks(content: Any) -> list[dict[str, object]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    blocks: list[dict[str, object]] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                blocks.append({"type": "text", "text": part})
            elif isinstance(part, Mapping) and part.get("type") in (None, "text"):
                text = part.get("text")
                if isinstance(text, str):
                    blocks.append({"type": "text", "text": text})
    return blocks or [{"type": "text", "text": ""}]


def _tool_call_blocks(raw: Any, *, id_offset: int = 1) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
        if not isinstance(fn, Mapping):
            continue
        name = str(fn.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        args: Any = fn.get("arguments") if "arguments" in fn else item.get("arguments")
        if "input" in item and args is None:
            args = item.get("input")
        if isinstance(args, str):
            try:
                parsed = json.loads(args) if args else {}
            except json.JSONDecodeError:
                parsed = {}
            args = parsed if isinstance(parsed, dict) else {}
        elif not isinstance(args, dict):
            args = {}
        call_id = str(item.get("id") or "") or f"toolu_{len(out) + id_offset}"
        out.append({"type": "tool_use", "id": call_id, "name": name, "input": args})
    return out


def convert_messages_to_anthropic(
    messages: Sequence[Mapping[str, Any]] | None,
    *,
    prompt: str | None = None,
    use_cache: bool = False,
    merge_consecutive: bool = False,
) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Translate OpenAI-shaped history into Anthropic ``(system, messages)``."""
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        return None, ([{"role": "user", "content": prompt}] if prompt is not None else [])
    rows = [dict(item) for item in messages if isinstance(item, Mapping)]
    if not rows:
        return None, ([{"role": "user", "content": prompt}] if prompt is not None else [])

    if merge_consecutive:
        return _convert_merged_anthropic(rows, use_cache=use_cache)
    return _convert_turn_anthropic(rows, prompt=prompt or "")


def _convert_turn_anthropic(
    rows: list[dict[str, Any]], *, prompt: str
) -> tuple[str | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
    body: list[Mapping[str, Any]] = []
    for item in rows:
        role = str(item.get("role") or "")
        if role in {"system", "developer"}:
            text = _text_from_content(item.get("content")).strip()
            if text:
                system_parts.append(text)
            continue
        body.append(item)

    out: list[dict[str, object]] = []
    pending_results: list[dict[str, object]] = []

    def _flush_results() -> None:
        nonlocal pending_results
        if pending_results:
            out.append({"role": "user", "content": pending_results})
            pending_results = []

    for item in body:
        role = str(item.get("role") or "")
        if role in {"tool", "function"}:
            content = item.get("content")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            pending_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": str(item.get("tool_call_id") or item.get("id") or ""),
                    "content": content,
                }
            )
            continue
        _flush_results()
        if role == "assistant":
            blocks: list[dict[str, object]] = []
            text = _text_from_content(item.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            blocks.extend(_tool_call_blocks(item.get("tool_calls")))
            if blocks:
                out.append({"role": "assistant", "content": blocks})
            continue
        text = _text_from_content(item.get("content"))
        out.append({"role": "user", "content": text if text else prompt})

    _flush_results()
    if not out:
        out = [{"role": "user", "content": prompt}]
    system = "\n".join(system_parts) if system_parts else None
    return system, out


def _convert_merged_anthropic(
    rows: list[dict[str, Any]], *, use_cache: bool
) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
    turns: list[dict[str, Any]] = []
    for raw in rows:
        role = str(raw.get("role") or "")
        if role == "system":
            system_parts.extend(str(b["text"]) for b in _text_blocks(raw.get("content")))
            continue
        if role == "tool":
            block: dict[str, object] = {
                "type": "tool_result",
                "tool_use_id": str(raw.get("tool_call_id") or ""),
                "content": str(raw.get("content") or ""),
            }
            if turns and turns[-1]["role"] == "user":
                turns[-1]["content"].append(block)
            else:
                turns.append({"role": "user", "content": [block]})
            continue
        if role not in ("user", "assistant"):
            continue
        blocks = _text_blocks(raw.get("content"))
        if role == "assistant":
            blocks.extend(_tool_call_blocks(raw.get("tool_calls"), id_offset=len(blocks)))
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    if turns and use_cache:
        last = turns[-1]["content"][-1]
        last["cache_control"] = {"type": "ephemeral"}
    system: str | list[dict[str, Any]] | None = None
    if any(system_parts):
        joined = "\n".join(system_parts)
        if use_cache:
            system = [{"type": "text", "text": joined, "cache_control": {"type": "ephemeral"}}]
        else:
            system = joined
    return system, turns


# ---------------------------------------------------------------------------
# Response block parsing & OpenAI ChatCompletion projection
# ---------------------------------------------------------------------------


def parse_anthropic_content(blocks: Any) -> tuple[str, str, tuple[dict[str, object], ...]]:
    """Extract ``(text, thought, tool_calls)`` from Anthropic ``content`` blocks."""
    if not isinstance(blocks, list):
        return "", "", ()
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[dict[str, object]] = []
    for item in blocks:
        if not isinstance(item, Mapping):
            continue
        kind = item.get("type")
        if kind == "text":
            text = item.get("text")
            if isinstance(text, str) and text:
                texts.append(text)
        elif kind == "thinking":
            text = item.get("thinking")
            if not isinstance(text, str) or not text.strip():
                alt = item.get("text")
                text = alt if isinstance(alt, str) else ""
            if isinstance(text, str) and text.strip():
                thoughts.append(text)
        elif kind == "tool_use":
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            args = item.get("input") if isinstance(item.get("input"), dict) else {}
            call_id = str(item.get("id") or "") or f"toolu_{len(calls) + 1}"
            calls.append({"id": call_id, "name": name, "arguments": args})
    return "".join(texts), "\n".join(thoughts), tuple(calls)


def anthropic_response_to_chat_completion(data: Mapping[str, Any], model: str) -> Any:
    """Convert an Anthropic Messages response dict into an OpenAI ``ChatCompletion``."""
    from openai.types.chat import ChatCompletion

    text_parts: list[str] = []
    tool_calls: list[dict[str, object]] = []
    for block in data.get("content") or []:
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(block.get("name") or ""),
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    },
                }
            )
    stop = str(data.get("stop_reason") or "")
    finish_reason = {"tool_use": "tool_calls", "max_tokens": "length", "end_turn": "stop"}.get(
        stop, "stop"
    )
    usage_raw = data.get("usage")
    usage: Mapping[str, Any] = usage_raw if isinstance(usage_raw, Mapping) else {}
    input_tokens = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    message: dict[str, object] = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return ChatCompletion.model_validate(
        {
            "id": data.get("id") or "messages",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(data.get("model") or model),
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": input_tokens + cache_read + cache_creation,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + cache_read + cache_creation + output_tokens,
                "prompt_tokens_details": {
                    "cached_tokens": cache_read,
                    "cache_creation_input_tokens": cache_creation,
                },
            },
        }
    )


# ---------------------------------------------------------------------------
# Anthropic Messages SSE Assembler (StreamConsumer)
# ---------------------------------------------------------------------------


def _json_object(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return cast(dict[str, object], value)


class MessagesAssembler:
    """Fold Anthropic Messages SSE frames into one Messages response document."""

    def __init__(
        self,
        *,
        source: str = "anthropic-http",
        redaction_sentinels: tuple[str, ...] = (),
    ) -> None:
        self._source = source
        self._sentinels = redaction_sentinels
        self.started = False
        self.done = False
        self.identity: MessageIdentity = {}
        self.blocks: dict[int, ContentBlock] = {}
        self.open_blocks: set[int] = set()
        self.fragments: dict[int, str] = {}
        self.usage: dict[str, object] = {}
        self.events: list[TextEvent] = []
        self.stop_reason: str | None = None
        self.stop_sequence: str | None = None
        self.characters = 0
        self.error_details: dict[str, str] | None = None

    def _emit(
        self,
        text: str,
        channel: Literal["assistant", "thought"],
        at: str,
        progress: StreamCounts,
    ) -> None:
        if not text:
            return
        self.characters += len(text)
        if channel == "assistant":
            progress["assistant_chars"] += len(text)
        else:
            progress["thought_chars"] += len(text)
        self.events.append(
            {
                "kind": "text",
                "channel": channel,
                "text": text,
                "source": self._source,
                "at": at,
            }
        )

    def feed(self, frame: str, *, at: str) -> dict[str, int]:
        counts = self.consume(frame, at=at)
        return {
            "assistant_chars": counts["assistant_chars"],
            "thought_chars": counts["thought_chars"],
            "tool_chars": counts["tool_chars"],
        }

    def consume(self, frame: str, *, at: str) -> StreamCounts:
        progress: StreamCounts = {"assistant_chars": 0, "thought_chars": 0, "tool_chars": 0}
        try:
            decoded = json.loads(frame)
        except json.JSONDecodeError as exc:
            raise StreamProtocolError("stream_bad_json") from exc
        event = _json_object(decoded)
        if event is None:
            raise StreamProtocolError("stream_event_invalid")
        kind = event.get("type")
        if not isinstance(kind, str):
            raise StreamProtocolError("stream_event_invalid")
        if kind == "error":
            raw = _json_object(event.get("error")) or {}
            details = {
                key: redact_text(str(raw[key])[:1000], extra_sentinels=self._sentinels)
                for key in ("type", "code", "message")
                if key in raw
            }
            self.error_details = details
            raise StreamProtocolError("stream_provider_error", details=details)
        if kind == "ping":
            return progress
        if self.done:
            raise StreamProtocolError("stream_event_after_stop")
        if kind == "message_start":
            self._handle_message_start(event)
            return progress
        if not self.started:
            raise StreamProtocolError("stream_missing_message_start")
        if kind == "message_delta":
            self._handle_message_delta(event)
            return progress
        if kind == "message_stop":
            if self.open_blocks:
                raise StreamProtocolError("stream_unclosed_blocks")
            self.done = True
            return progress
        index = event.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise StreamProtocolError("stream_block_index_invalid")
        if kind == "content_block_start":
            self._handle_block_start(index, event, at=at, progress=progress)
            return progress
        if index not in self.open_blocks:
            raise StreamProtocolError("stream_block_not_open")
        if kind == "content_block_stop":
            self._handle_block_stop(index)
            return progress
        if kind != "content_block_delta":
            raise StreamProtocolError("stream_event_type_unsupported")
        self._handle_block_delta(index, event, at=at, progress=progress)
        return progress

    def _handle_message_start(self, event: dict[str, object]) -> None:
        if self.started:
            raise StreamProtocolError("stream_duplicate_message_start")
        message = _json_object(event.get("message"))
        if message is None:
            raise StreamProtocolError("stream_message_start_invalid")
        if message.get("content") not in ([], None):
            raise StreamProtocolError("stream_initial_content_unsupported")
        self.started = True
        for key in ("id", "model", "role", "type"):
            val = message.get(key)
            if isinstance(val, str):
                self.identity[key] = val  # type: ignore[literal-required]
        usage = _json_object(message.get("usage"))
        if usage is not None:
            self.usage.update(usage)

    def _handle_message_delta(self, event: dict[str, object]) -> None:
        delta = _json_object(event.get("delta"))
        if delta is None:
            raise StreamProtocolError("stream_message_delta_invalid")
        stop_reason = delta.get("stop_reason")
        if isinstance(stop_reason, str):
            self.stop_reason = stop_reason
        elif stop_reason is not None:
            raise StreamProtocolError("stream_message_delta_invalid")
        if "stop_sequence" in delta:
            stop_sequence = delta["stop_sequence"]
            if stop_sequence is not None and not isinstance(stop_sequence, str):
                raise StreamProtocolError("stream_message_delta_invalid")
            self.stop_sequence = stop_sequence
        usage = _json_object(event.get("usage"))
        if usage is not None:
            self.usage.update(usage)

    def _handle_block_start(
        self,
        index: int,
        event: dict[str, object],
        *,
        at: str,
        progress: StreamCounts,
    ) -> None:
        if index in self.blocks:
            raise StreamProtocolError("stream_duplicate_block")
        raw_block = _json_object(event.get("content_block"))
        if raw_block is None:
            raise StreamProtocolError("stream_block_type_unsupported")
        block_type = raw_block.get("type")
        if not isinstance(block_type, str) or block_type not in _SUPPORTED_BLOCKS:
            raise StreamProtocolError("stream_block_type_unsupported")
        if len(self.blocks) >= 1024:
            raise StreamProtocolError("stream_block_count_exceeded")
        self.characters += len(json.dumps(raw_block, ensure_ascii=False))
        if self.characters > MAX_BUFFER:
            raise StreamProtocolError("stream_output_too_large")
        if block_type in {"text", "thinking"}:
            field_name = "text" if block_type == "text" else "thinking"
            initial = raw_block.get(field_name, "")
            if not isinstance(initial, str):
                raise StreamProtocolError("stream_initial_text_invalid")
        block = cast(ContentBlock, copy.deepcopy(raw_block))
        self.blocks[index] = block
        self.open_blocks.add(index)
        if block_type == "text":
            initial_text = block.get("text")
            if isinstance(initial_text, str):
                self._emit(initial_text, "assistant", at, progress)
        elif block_type == "thinking":
            initial_thought = block.get("thinking")
            if isinstance(initial_thought, str):
                self._emit(initial_thought, "thought", at, progress)

    def _handle_block_stop(self, index: int) -> None:
        block = self.blocks[index]
        if block.get("type") == "tool_use":
            block_id = block.get("id")
            block_name = block.get("name")
            if (
                not isinstance(block_id, str)
                or not block_id
                or not isinstance(block_name, str)
                or not block_name
            ):
                raise StreamProtocolError("stream_tool_identity_missing")
            if index in self.fragments:
                try:
                    value = json.loads(self.fragments[index])
                except json.JSONDecodeError as exc:
                    raise StreamProtocolError("stream_tool_json_incomplete") from exc
                if not isinstance(value, dict):
                    raise StreamProtocolError("stream_tool_input_not_object")
                block["input"] = cast(dict[str, object], value)
            else:
                initial_input = block.get("input")
                if initial_input is not None and not isinstance(initial_input, dict):
                    raise StreamProtocolError("stream_tool_input_not_object")
        self.open_blocks.remove(index)

    def _handle_block_delta(
        self,
        index: int,
        event: dict[str, object],
        *,
        at: str,
        progress: StreamCounts,
    ) -> None:
        block = self.blocks[index]
        delta = _json_object(event.get("delta"))
        if delta is None:
            raise StreamProtocolError("stream_block_delta_invalid")
        dtype = delta.get("type")
        if dtype == "text_delta" and block.get("type") == "text":
            part = delta.get("text")
            if not isinstance(part, str):
                raise StreamProtocolError("stream_text_delta_invalid")
            block["text"] = str(block.get("text") or "") + part
            self._emit(part, "assistant", at, progress)
        elif dtype == "thinking_delta" and block.get("type") == "thinking":
            part = delta.get("thinking")
            if not isinstance(part, str):
                raise StreamProtocolError("stream_thinking_delta_invalid")
            block["thinking"] = str(block.get("thinking") or "") + part
            self._emit(part, "thought", at, progress)
        elif dtype == "signature_delta" and block.get("type") == "thinking":
            part = delta.get("signature")
            if not isinstance(part, str):
                raise StreamProtocolError("stream_signature_delta_invalid")
            block["signature"] = str(block.get("signature") or "") + part
            self.characters += len(part)
        elif dtype == "input_json_delta" and block.get("type") == "tool_use":
            part = delta.get("partial_json")
            if not isinstance(part, str):
                raise StreamProtocolError("stream_tool_delta_invalid")
            self.fragments[index] = self.fragments.get(index, "") + part
            progress["tool_chars"] += len(part)
            self.characters += len(part)
        else:
            raise StreamProtocolError("stream_delta_type_mismatch")
        if self.characters > MAX_BUFFER or len(self.events) > MAX_EVENTS:
            raise StreamProtocolError("stream_output_too_large")

    def finish(self) -> MessagesResponse:
        return self.result()

    def result(self) -> MessagesResponse:
        if not self.done:
            raise StreamProtocolError("stream_missing_message_stop")
        stop_reason = self.stop_reason
        if stop_reason == "refusal":
            return self._document(stop_reason)
        if not isinstance(stop_reason, str) or stop_reason not in _VALID_STOP_REASONS:
            msg = f"stream_incomplete:{stop_reason}"
            raise StreamProtocolError(msg)
        blocks = [self.blocks[i] for i in sorted(self.blocks)]
        if not any(
            (block.get("type") == "text" and str(block.get("text") or "").strip())
            or block.get("type") == "tool_use"
            for block in blocks
        ):
            raise StreamProtocolError("stream_empty_answer")
        has_tools = any(block.get("type") == "tool_use" for block in blocks)
        if (stop_reason == "tool_use") != has_tools:
            raise StreamProtocolError("stream_tool_stop_mismatch")
        return self._document(stop_reason)

    def snapshot(self) -> StreamSnapshot:
        assistant = "".join(e["text"] for e in self.events if e["channel"] == "assistant")
        thought = "".join(e["text"] for e in self.events if e["channel"] == "thought")
        return StreamSnapshot(
            text=assistant,
            thought=thought,
            usage=dict(self.usage) if self.usage else None,
            stop_reason=self.stop_reason,
            status="completed" if self.done else "incomplete",
            events=tuple(cast(dict[str, object], dict(e)) for e in self.events),
            error_details=dict(self.error_details) if self.error_details else None,
        )

    def partial_tool_calls(self) -> list[dict[str, object]]:
        return [
            {
                "index": index,
                "id": block.get("id"),
                "name": block.get("name"),
                "partial_json": self.fragments.get(index, ""),
            }
            for index, block in sorted(self.blocks.items())
            if block.get("type") == "tool_use"
        ]

    def _document(self, stop_reason: str) -> MessagesResponse:
        blocks = [self.blocks[i] for i in sorted(self.blocks)]
        raw = cast(
            MessagesResponse,
            {
                **self.identity,
                "content": blocks,
                "stop_reason": stop_reason,
                "stop_sequence": self.stop_sequence,
            },
        )
        if self.usage:
            raw["usage"] = self.usage
        return raw


def assemble_messages_from_lines(lines: Iterable[str]) -> dict[str, object]:
    """Fold Anthropic Messages SSE lines into one non-stream-shaped message dict (for miniswe)."""
    message: dict[str, Any] = {"content": [], "usage": {}}
    blocks: dict[int, dict[str, Any]] = {}
    tool_json: dict[int, list[str]] = {}
    stop_reason: str | None = None
    for raw_line in lines:
        line = raw_line.strip() if isinstance(raw_line, str) else ""
        if (
            not line
            or line.startswith(":")
            or line.startswith("event:")
            or not line.startswith("data:")
        ):
            continue
        body = line[5:].strip()
        if not body or body == "[DONE]":
            continue
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "message_start":
            msg = obj.get("message")
            if isinstance(msg, dict):
                for key in ("id", "model", "role"):
                    if msg.get(key) is not None:
                        message[key] = msg[key]
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    message["usage"].update(usage)
        elif kind == "content_block_start":
            index = int(obj.get("index") or 0)
            block = obj.get("content_block")
            block = block if isinstance(block, dict) else {}
            wire_type = str(block.get("type") or "text")
            if wire_type == "text":
                blocks[index] = {"type": "text", "text": str(block.get("text") or "")}
            elif wire_type == "tool_use":
                blocks[index] = {
                    "type": "tool_use",
                    "id": str(block.get("id") or ""),
                    "name": str(block.get("name") or ""),
                }
        elif kind == "content_block_delta":
            index = int(obj.get("index") or 0)
            current = blocks.get(index)
            if not isinstance(current, dict):
                current = {"type": "text", "text": ""}
                blocks[index] = current
            delta = obj.get("delta")
            if not isinstance(delta, dict):
                continue
            delta_type = delta.get("type")
            if delta_type == "text_delta" and isinstance(delta.get("text"), str):
                current["text"] = str(current.get("text") or "") + delta["text"]
            elif delta_type == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                tool_json.setdefault(index, []).append(delta["partial_json"])
        elif kind == "content_block_stop":
            index = int(obj.get("index") or 0)
            current = blocks.get(index)
            if isinstance(current, dict) and current.get("type") == "tool_use":
                current["input"] = _parse_tool_json(tool_json.get(index))
        elif kind == "message_delta":
            delta = obj.get("delta")
            if isinstance(delta, dict) and delta.get("stop_reason"):
                stop_reason = str(delta["stop_reason"])
            usage = obj.get("usage")
            if isinstance(usage, dict):
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                ):
                    if usage.get(key) is not None:
                        message["usage"][key] = usage[key]
        elif kind == "error":
            error = obj.get("error")
            error = error if isinstance(error, dict) else {}
            error_type = str(error.get("type") or "")
            msg_text = f"messages_stream_error:{json.dumps(error)[:400]}"
            if error_type in {"overloaded_error", "api_error", "rate_limit_error"}:
                raise TransportStall(msg_text, kind="http")
            raise_protocol_error(msg_text)
    if not blocks:
        raise TransportStall("messages_stream_empty", kind="transport")
    for index, current in blocks.items():
        if current.get("type") == "tool_use" and "input" not in current:
            current["input"] = _parse_tool_json(tool_json.get(index))
    message["content"] = [blocks[i] for i in sorted(blocks)]
    message["stop_reason"] = stop_reason or "end_turn"
    return message


def _parse_tool_json(parts: list[str] | None) -> dict[str, object]:
    raw = "".join(parts or [])
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


__all__ = [
    "ContentBlock",
    "MessageIdentity",
    "MessagesAssembler",
    "MessagesResponse",
    "StreamCounts",
    "TextEvent",
    "anthropic_response_to_chat_completion",
    "anthropic_tools",
    "apply_adaptive_thinking",
    "assemble_messages_from_lines",
    "build_anthropic_messages_payload",
    "convert_messages_to_anthropic",
    "parse_anthropic_content",
]
