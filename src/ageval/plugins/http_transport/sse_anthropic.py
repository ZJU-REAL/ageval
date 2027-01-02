"""Shared Anthropic Messages wire helpers: SSE assembly, adaptive thinking, and translation."""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ageval.evidence.redaction import redact_text
from ageval.model.errors import TransportStall
from ageval.plugins.http_transport.errors import StreamProtocolError, raise_protocol_error
from ageval.plugins.http_transport.sse import MAX_BUFFER
from ageval.plugins.http_transport.sse_openai import (
    BaseStreamAssembler,
    normalize_openai_tools,
    parse_frame_dict,
    parse_json_object,
    require_index,
    unwrap_fn,
    validate_tool_json,
)
from ageval.plugins.http_transport.stall_watch import StreamSnapshot

_SUPPORTED_BLOCKS = frozenset({"text", "thinking", "redacted_thinking", "tool_use"})
_VALID_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "tool_use"})
_MESSAGES_PASSTHROUGH = frozenset({"temperature", "top_p", "top_k", "stop_sequences", "metadata"})
_DELTA_SPEC = {
    ("text_delta", "text"): ("text", "text", "stream_text_delta_invalid", "assistant"),
    ("thinking_delta", "thinking"): (
        "thinking",
        "thinking",
        "stream_thinking_delta_invalid",
        "thought",
    ),
    ("signature_delta", "thinking"): (
        "signature",
        "signature",
        "stream_signature_delta_invalid",
        None,
    ),
    ("input_json_delta", "tool_use"): ("partial_json", None, "stream_tool_delta_invalid", "tool"),
}


# ---------------------------------------------------------------------------
# Tool / message / thinking conversion
# ---------------------------------------------------------------------------


def anthropic_tools(
    tools: Sequence[Mapping[str, Any]] | None, *, include_empty_description: bool = False
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for item in normalize_openai_tools(tools):
        fn = unwrap_fn(item)
        if not (name := str(fn.get("name") or "").strip()):
            continue
        schema = fn.get("parameters")
        row: dict[str, object] = {
            "name": name,
            "input_schema": (
                dict(schema)
                if isinstance(schema, Mapping)
                else {"type": "object", "properties": {}}
            ),
        }
        desc = fn.get("description")
        if isinstance(desc, str) and desc.strip():
            row["description"] = desc
        elif include_empty_description:
            row["description"] = str(desc or "")
        out.append(row)
    return out


def apply_adaptive_thinking(payload: dict[str, Any], effort: Any) -> None:
    if isinstance(effort, str) and (tier := effort.strip().lower()) and tier != "none":
        payload["thinking"] = {"type": "adaptive"}
        payload["output_config"] = {"effort": tier}


def build_anthropic_messages_payload(
    *,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    extra_body: Mapping[str, Any] | None = None,
    stream: bool = False,
    prompt_cache: bool = True,
) -> dict[str, object]:
    body_opts = dict(extra_body or {})
    effort = body_opts.pop("reasoning_effort", None)
    body_opts.pop("timeout", None)
    system, turns = convert_messages_to_anthropic(
        messages, use_cache=prompt_cache, merge_consecutive=True
    )
    max_tokens = body_opts.get("max_tokens")
    payload: dict[str, object] = {
        "model": model,
        "messages": turns,
        "max_tokens": max_tokens if isinstance(max_tokens, int) and max_tokens > 0 else 8192,
    }
    if system:
        payload["system"] = system
    if (
        isinstance(tools, list)
        and tools
        and (wire_tools := anthropic_tools(tools, include_empty_description=True))
    ):
        payload["tools"] = wire_tools
    apply_adaptive_thinking(payload, effort)
    for key, value in body_opts.items():
        if key in _MESSAGES_PASSTHROUGH or key.startswith("anthropic_"):
            payload[key] = value
    if stream:
        payload["stream"] = True
    return payload


def _text_parts(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if isinstance(item, str):
                out.append(item)
            elif (
                isinstance(item, Mapping)
                and item.get("type") in (None, "text")
                and isinstance(item.get("text"), str)
            ):
                out.append(item["text"])
        return out
    return []


def _tool_call_blocks(raw: Any, *, id_offset: int = 1) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        fn = unwrap_fn(item)
        if not (name := str(fn.get("name") or item.get("name") or "").strip()):
            continue
        raw_args = fn.get("arguments") if "arguments" in fn else item.get("arguments")
        if "input" in item and raw_args is None:
            raw_args = item.get("input")
        cid = str(item.get("id") or "") or f"toolu_{len(out) + id_offset}"
        out.append(
            {"type": "tool_use", "id": cid, "name": name, "input": parse_json_object(raw_args)}
        )
    return out


def convert_messages_to_anthropic(
    messages: Sequence[Mapping[str, Any]] | None,
    *,
    prompt: str | None = None,
    use_cache: bool = False,
    merge_consecutive: bool = False,
) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Translate OpenAI-shaped history into Anthropic ``(system, messages)``."""
    rows = (
        [dict(item) for item in messages if isinstance(item, Mapping)]
        if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes))
        else []
    )
    if not rows:
        return None, ([{"role": "user", "content": prompt}] if prompt is not None else [])
    if merge_consecutive:
        return _convert_merged(rows, use_cache=use_cache)
    return _convert_turns(rows, prompt=prompt or "")


def _convert_turns(
    rows: list[dict[str, object]], *, prompt: str
) -> tuple[str | None, list[dict[str, object]]]:
    system_parts: list[str] = []
    out: list[dict[str, object]] = []
    pending: list[dict[str, object]] = []

    def _flush() -> None:
        if pending:
            out.append({"role": "user", "content": list(pending)})
            pending.clear()

    for item in rows:
        role = str(item.get("role") or "")
        if role in {"system", "developer"}:
            if text := "".join(_text_parts(item.get("content"))).strip():
                system_parts.append(text)
        elif role in {"tool", "function"}:
            content = item.get("content")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            pending.append(
                {
                    "type": "tool_result",
                    "tool_use_id": str(item.get("tool_call_id") or item.get("id") or ""),
                    "content": content,
                }
            )
        else:
            _flush()
            text = "".join(_text_parts(item.get("content")))
            if role == "assistant":
                blocks: list[dict[str, object]] = [{"type": "text", "text": text}] if text else []
                blocks.extend(_tool_call_blocks(item.get("tool_calls")))
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": "user", "content": text or prompt})
    _flush()
    return (
        "\n".join(system_parts) if system_parts else None,
        out or [{"role": "user", "content": prompt}],
    )


def _convert_merged(
    rows: list[dict[str, object]], *, use_cache: bool
) -> tuple[str | list[dict[str, object]] | None, list[dict[str, object]]]:
    system_parts: list[str] = []
    turns: list[dict[str, object]] = []

    def _append(role: str, blocks: list[dict[str, object]]) -> None:
        if turns and turns[-1]["role"] == role and isinstance(turns[-1]["content"], list):
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})

    for raw in rows:
        role = str(raw.get("role") or "")
        if role == "system":
            system_parts.extend(_text_parts(raw.get("content")) or [""])
        elif role == "tool":
            _append(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": str(raw.get("tool_call_id") or ""),
                        "content": str(raw.get("content") or ""),
                    }
                ],
            )
        elif role in ("user", "assistant"):
            parts = _text_parts(raw.get("content"))
            blocks: list[dict[str, object]] = [{"type": "text", "text": p} for p in parts] or [
                {"type": "text", "text": ""}
            ]
            if role == "assistant":
                blocks.extend(_tool_call_blocks(raw.get("tool_calls"), id_offset=len(blocks)))
            _append(role, blocks)
    if turns and use_cache and isinstance(last_content := turns[-1]["content"], list):
        last_content[-1]["cache_control"] = {"type": "ephemeral"}
    system: str | list[dict[str, object]] | None = None
    if any(system_parts):
        joined = "\n".join(system_parts)
        system = (
            [{"type": "text", "text": joined, "cache_control": {"type": "ephemeral"}}]
            if use_cache
            else joined
        )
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
        if kind == "text" and isinstance(text := item.get("text"), str) and text:
            texts.append(text)
        elif kind == "thinking":
            text = item.get("thinking")
            if not isinstance(text, str) or not text.strip():
                text = item.get("text") if isinstance(item.get("text"), str) else ""
            if isinstance(text, str) and text.strip():
                thoughts.append(text)
        elif kind == "tool_use" and (name := str(item.get("name") or "").strip()):
            args = item.get("input") if isinstance(item.get("input"), dict) else {}
            cid = str(item.get("id") or "") or f"toolu_{len(calls) + 1}"
            calls.append({"id": cid, "name": name, "arguments": args})
    return "".join(texts), "\n".join(thoughts), tuple(calls)


def anthropic_response_to_chat_completion(data: Mapping[str, Any], model: str) -> Any:
    """Convert an Anthropic Messages response dict into an OpenAI ``ChatCompletion``."""
    from openai.types.chat import ChatCompletion

    blocks = [b for b in (data.get("content") or ()) if isinstance(b, Mapping)]
    text = "".join(
        b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)
    )
    tool_calls = [
        {
            "id": str(b.get("id") or ""),
            "type": "function",
            "function": {
                "name": str(b.get("name") or ""),
                "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False),
            },
        }
        for b in blocks
        if b.get("type") == "tool_use"
    ]
    finish_reason = {"tool_use": "tool_calls", "max_tokens": "length", "end_turn": "stop"}.get(
        str(data.get("stop_reason") or ""), "stop"
    )
    usage: Mapping[str, Any] = data["usage"] if isinstance(data.get("usage"), Mapping) else {}
    inp = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_create = int(usage.get("cache_creation_input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    message: dict[str, object] = {"role": "assistant", "content": text or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return ChatCompletion.model_validate(
        {
            "id": data.get("id") or "messages",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(data.get("model") or model),
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
            "usage": {
                "prompt_tokens": inp + cache_read + cache_create,
                "completion_tokens": out_tok,
                "total_tokens": inp + cache_read + cache_create + out_tok,
                "prompt_tokens_details": {
                    "cached_tokens": cache_read,
                    "cache_creation_input_tokens": cache_create,
                },
            },
        }
    )


# ---------------------------------------------------------------------------
# Anthropic Messages SSE Assembler (StreamConsumer)
# ---------------------------------------------------------------------------


class MessagesAssembler(BaseStreamAssembler):
    """Fold Anthropic Messages SSE frames into one Messages response document."""

    def __init__(
        self, *, source: str = "anthropic-http", redaction_sentinels: tuple[str, ...] = ()
    ) -> None:
        super().__init__(source=source)
        self._sentinels = redaction_sentinels
        self.started = False
        self.blocks: dict[int, dict[str, object]] = {}
        self.open_blocks: set[int] = set()
        self.fragments: dict[int, str] = {}
        self.usage: dict[str, object] = {}
        self.stop_reason: str | None = None
        self.stop_sequence: str | None = None

    def consume(self, frame: str, *, at: str) -> dict[str, int]:
        progress = {"assistant_chars": 0, "thought_chars": 0, "tool_chars": 0}
        event = parse_frame_dict(frame, not_object_err="stream_event_invalid")
        kind = event.get("type")
        if not isinstance(kind, str):
            raise StreamProtocolError("stream_event_invalid")
        if kind == "error":
            raw = event["error"] if isinstance(event.get("error"), dict) else {}
            details: dict[str, object] = {
                k: redact_text(str(raw[k])[:1000], extra_sentinels=self._sentinels)
                for k in ("type", "code", "message")
                if k in raw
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
        index = require_index(event.get("index"), "stream_block_index_invalid")
        if kind == "content_block_start":
            self._handle_block_start(index, event, at=at, progress=progress)
        elif index not in self.open_blocks:
            raise StreamProtocolError("stream_block_not_open")
        elif kind == "content_block_stop":
            self._handle_block_stop(index)
        elif kind == "content_block_delta":
            self._handle_block_delta(index, event, at=at, progress=progress)
        else:
            raise StreamProtocolError("stream_event_type_unsupported")
        return progress

    feed = consume

    def _handle_message_start(self, event: Mapping[str, Any]) -> None:
        if self.started:
            raise StreamProtocolError("stream_duplicate_message_start")
        message = event.get("message")
        if not isinstance(message, dict):
            raise StreamProtocolError("stream_message_start_invalid")
        if message.get("content") not in ([], None):
            raise StreamProtocolError("stream_initial_content_unsupported")
        self.started = True
        for key in ("id", "model", "role", "type"):
            if isinstance(val := message.get(key), str):
                self.identity[key] = val
        if isinstance(usage := message.get("usage"), dict):
            self.usage.update(usage)

    def _handle_message_delta(self, event: Mapping[str, Any]) -> None:
        delta = event.get("delta")
        if not isinstance(delta, dict):
            raise StreamProtocolError("stream_message_delta_invalid")
        stop_reason = delta.get("stop_reason")
        if isinstance(stop_reason, str):
            self.stop_reason = stop_reason
        elif stop_reason is not None:
            raise StreamProtocolError("stream_message_delta_invalid")
        if "stop_sequence" in delta:
            stop_seq = delta["stop_sequence"]
            if stop_seq is not None and not isinstance(stop_seq, str):
                raise StreamProtocolError("stream_message_delta_invalid")
            self.stop_sequence = stop_seq
        if isinstance(usage := event.get("usage"), dict):
            self.usage.update(usage)

    def _handle_block_start(
        self, index: int, event: Mapping[str, Any], *, at: str, progress: dict[str, int]
    ) -> None:
        if index in self.blocks:
            raise StreamProtocolError("stream_duplicate_block")
        raw_block = event.get("content_block")
        if not isinstance(raw_block, dict) or raw_block.get("type") not in _SUPPORTED_BLOCKS:
            raise StreamProtocolError("stream_block_type_unsupported")
        if len(self.blocks) >= 1024:
            raise StreamProtocolError("stream_block_count_exceeded")
        self.characters += len(json.dumps(raw_block, ensure_ascii=False))
        if self.characters > MAX_BUFFER:
            raise StreamProtocolError("stream_output_too_large")
        block_type = str(raw_block["type"])
        if block_type in {"text", "thinking"} and not isinstance(
            raw_block.get(block_type, ""), str
        ):
            raise StreamProtocolError("stream_initial_text_invalid")
        block: dict[str, object] = copy.deepcopy(raw_block)
        self.blocks[index] = block
        self.open_blocks.add(index)
        if (
            block_type in {"text", "thinking"}
            and isinstance(initial := block.get(block_type), str)
            and initial
        ):
            ch = "assistant" if block_type == "text" else "thought"
            self._emit_text(ch, initial, at=at, progress=progress, metric=f"{ch}_chars")

    def _handle_block_stop(self, index: int) -> None:
        block = self.blocks[index]
        if block.get("type") == "tool_use":
            if not (
                isinstance(block.get("id"), str)
                and block["id"]
                and isinstance(block.get("name"), str)
                and block["name"]
            ):
                raise StreamProtocolError("stream_tool_identity_missing")
            if index in self.fragments:
                block["input"] = validate_tool_json(
                    self.fragments[index], not_object_err="stream_tool_input_not_object"
                )
            elif block.get("input") is not None and not isinstance(block["input"], dict):
                raise StreamProtocolError("stream_tool_input_not_object")
        self.open_blocks.remove(index)

    def _handle_block_delta(
        self, index: int, event: Mapping[str, Any], *, at: str, progress: dict[str, int]
    ) -> None:
        block = self.blocks[index]
        delta = event.get("delta")
        if not isinstance(delta, dict):
            raise StreamProtocolError("stream_block_delta_invalid")
        spec = _DELTA_SPEC.get((str(delta.get("type") or ""), str(block.get("type") or "")))
        if spec is None:
            raise StreamProtocolError("stream_delta_type_mismatch")
        delta_key, block_key, invalid_err, channel = spec
        part = delta.get(delta_key)
        if not isinstance(part, str):
            raise StreamProtocolError(invalid_err)
        if block_key is not None:
            block[block_key] = str(block.get(block_key) or "") + part
        if channel in {"assistant", "thought"}:
            if part:
                self._emit_text(channel, part, at=at, progress=progress, metric=f"{channel}_chars")
        elif channel == "tool":
            self.fragments[index] = self.fragments.get(index, "") + part
            progress["tool_chars"] += len(part)
            self.characters += len(part)
        else:
            self.characters += len(part)
        self._check_bounds()

    def result(self) -> dict[str, Any]:
        if not self.done:
            raise StreamProtocolError("stream_missing_message_stop")
        stop = self.stop_reason
        if stop == "refusal":
            return self._document(stop)
        if not isinstance(stop, str) or stop not in _VALID_STOP_REASONS:
            msg = f"stream_incomplete:{stop}"
            raise StreamProtocolError(msg)
        blocks = [self.blocks[i] for i in sorted(self.blocks)]
        if not any(
            (b.get("type") == "text" and str(b.get("text") or "").strip())
            or b.get("type") == "tool_use"
            for b in blocks
        ):
            raise StreamProtocolError("stream_empty_answer")
        if (stop == "tool_use") != any(b.get("type") == "tool_use" for b in blocks):
            raise StreamProtocolError("stream_tool_stop_mismatch")
        return self._document(stop)

    finish = result

    def snapshot(self) -> StreamSnapshot:
        return StreamSnapshot(
            text="".join(e["text"] for e in self.events if e["channel"] == "assistant"),
            thought="".join(e["text"] for e in self.events if e["channel"] == "thought"),
            usage=dict(self.usage) if self.usage else None,
            stop_reason=self.stop_reason,
            status="completed" if self.done else "incomplete",
            events=tuple(dict(e) for e in self.events),
            error_details=dict(self.error_details) if self.error_details else None,
        )

    def partial_tool_calls(self) -> list[dict[str, object]]:
        return [
            {
                "index": idx,
                "id": b.get("id"),
                "name": b.get("name"),
                "partial_json": self.fragments.get(idx, ""),
            }
            for idx, b in sorted(self.blocks.items())
            if b.get("type") == "tool_use"
        ]

    def _document(self, stop_reason: str) -> dict[str, Any]:
        raw: dict[str, Any] = {
            **self.identity,
            "content": [self.blocks[i] for i in sorted(self.blocks)],
            "stop_reason": stop_reason,
            "stop_sequence": self.stop_sequence,
        }
        if self.usage:
            raw["usage"] = self.usage
        return raw


def _parse_stream_tool_input(raw: str) -> dict[str, object]:
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TransportStall("messages_stream_tool_json_invalid", kind="transport") from exc
    if not isinstance(parsed, dict):
        raise TransportStall("messages_stream_tool_input_not_object", kind="transport")
    return parsed


def assemble_messages_from_lines(lines: Iterable[str]) -> dict[str, object]:
    """Fold Anthropic Messages SSE lines into one non-stream-shaped message dict (for miniswe)."""
    usage_out: dict[str, object] = {}
    message: dict[str, object] = {"content": [], "usage": usage_out}
    blocks: dict[int, dict[str, object]] = {}
    tool_json: dict[int, list[str]] = {}
    stop_reason: str | None = None
    saw_stop = False
    for raw_line in lines:
        line = raw_line.strip() if isinstance(raw_line, str) else ""
        if not line.startswith("data:") or not (body := line[5:].strip()) or body == "[DONE]":
            continue
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "message_start" and isinstance(msg := obj.get("message"), dict):
            for key in ("id", "model", "role"):
                if msg.get(key) is not None:
                    message[key] = msg[key]
            if isinstance(u := msg.get("usage"), dict):
                usage_out.update(u)
        elif kind == "content_block_start":
            idx = int(obj.get("index") or 0)
            blk = obj["content_block"] if isinstance(obj.get("content_block"), dict) else {}
            wtype = str(blk.get("type") or "")
            if wtype == "text":
                blocks[idx] = {"type": "text", "text": str(blk.get("text") or "")}
            elif wtype == "tool_use":
                block: dict[str, object] = {
                    "type": "tool_use",
                    "id": str(blk.get("id") or ""),
                    "name": str(blk.get("name") or ""),
                }
                if isinstance(blk_input := blk.get("input"), dict) and blk_input:
                    block["input"] = blk_input
                blocks[idx] = block
            elif wtype == "thinking":
                block = {"type": "thinking", "thinking": str(blk.get("thinking") or "")}
                if isinstance(sig := blk.get("signature"), str) and sig:
                    block["signature"] = sig
                blocks[idx] = block
            elif wtype == "redacted_thinking":
                blocks[idx] = copy.deepcopy(blk)
        elif kind == "content_block_delta" and isinstance(delta := obj.get("delta"), dict):
            idx = int(obj.get("index") or 0)
            dtype = delta.get("type")
            if dtype == "text_delta" and isinstance(delta.get("text"), str):
                cur = blocks.setdefault(idx, {"type": "text", "text": ""})
                cur["text"] = str(cur.get("text") or "") + delta["text"]
            elif dtype == "thinking_delta" and isinstance(delta.get("thinking"), str):
                cur = blocks.setdefault(idx, {"type": "thinking", "thinking": ""})
                cur["thinking"] = str(cur.get("thinking") or "") + delta["thinking"]
            elif dtype == "signature_delta" and isinstance(delta.get("signature"), str):
                cur = blocks.setdefault(idx, {"type": "thinking", "thinking": ""})
                cur["signature"] = str(cur.get("signature") or "") + delta["signature"]
            elif dtype == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                tool_json.setdefault(idx, []).append(delta["partial_json"])
        elif kind == "content_block_stop":
            idx = int(obj.get("index") or 0)
            if isinstance(cur := blocks.get(idx), dict) and cur.get("type") == "tool_use":
                has_deltas = idx in tool_json
                raw_tool_json = "".join(tool_json.pop(idx, ()))
                if has_deltas or "input" not in cur:
                    cur["input"] = _parse_stream_tool_input(raw_tool_json)
        elif kind == "message_delta":
            if isinstance(delta := obj.get("delta"), dict) and delta.get("stop_reason"):
                stop_reason = str(delta["stop_reason"])
            if isinstance(u := obj.get("usage"), dict):
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                ):
                    if u.get(key) is not None:
                        usage_out[key] = u[key]
        elif kind == "message_stop":
            saw_stop = True
        elif kind == "error":
            err = obj["error"] if isinstance(obj.get("error"), dict) else {}
            msg_text = f"messages_stream_error:{json.dumps(err)[:400]}"
            if str(err.get("type") or "") in {"overloaded_error", "api_error", "rate_limit_error"}:
                raise TransportStall(msg_text, kind="http")
            raise_protocol_error(msg_text)
    if not saw_stop:
        raise TransportStall("messages_stream_incomplete", kind="transport")
    if not any(
        (cur.get("type") == "text" and bool(str(cur.get("text") or "").strip()))
        or cur.get("type") == "tool_use"
        for cur in blocks.values()
    ):
        raise TransportStall("messages_stream_empty", kind="transport")
    for idx, cur in blocks.items():
        if cur.get("type") == "tool_use" and (idx in tool_json or "input" not in cur):
            cur["input"] = _parse_stream_tool_input("".join(tool_json.pop(idx, ())))
    message["content"] = [blocks[i] for i in sorted(blocks)]
    message["stop_reason"] = stop_reason or "end_turn"
    return message
