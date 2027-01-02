"""miniswe Anthropic Messages path: conversion, cache_control, usage mapping."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SRC = ROOT / "plugins" / "miniswe" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from miniswe_plugin.llm_client import post_messages_api  # noqa: E402

from ageval.model.errors import TransportStall  # noqa: E402
from ageval.plugins.http_transport.sse_anthropic import (  # noqa: E402
    anthropic_tools,
    assemble_messages_from_lines,
    convert_messages_to_anthropic,
    parse_anthropic_content,
)

BASH = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "run a command",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
    },
}


def test_conversion_without_cache_control_for_strict_gateways() -> None:
    system, turns = convert_messages_to_anthropic(
        [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "hi"},
        ],
        use_cache=False,
        merge_consecutive=True,
    )
    assert system == "SYS"
    assert "cache_control" not in json.dumps(turns)


def test_conversion_keeps_tool_round_trip_and_cache_breakpoints() -> None:
    system, turns = convert_messages_to_anthropic(
        [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "run",
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "bash", "arguments": '{"command": "ls"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "t1", "content": "a.txt"},
        ],
        use_cache=True,
        merge_consecutive=True,
    )
    assert system == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert turns[1]["content"][-1] == {
        "type": "tool_use",
        "id": "t1",
        "name": "bash",
        "input": {"command": "ls"},
    }
    result_block = dict(turns[2]["content"][0])
    assert result_block.pop("cache_control") == {"type": "ephemeral"}
    assert result_block == {
        "type": "tool_result",
        "tool_use_id": "t1",
        "content": "a.txt",
    }
    assert turns[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}


def test_tools_convert_to_anthropic_schema() -> None:
    tools = anthropic_tools([BASH], include_empty_description=True)
    assert tools == [
        {
            "name": "bash",
            "description": "run a command",
            "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}},
        }
    ]


class _Messages(BaseHTTPRequestHandler):
    seen: dict[str, Any] = {}

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Messages.seen = {"path": self.path, "body": body, "headers": dict(self.headers)}
        payload = {
            "id": "msg_1",
            "model": body.get("model"),
            "content": [
                {"type": "text", "text": "calling"},
                {"type": "tool_use", "id": "toolu_1", "name": "bash", "input": {"command": "ls"}},
            ],
            "stop_reason": "tool_use",
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 1000,
                "cache_creation_input_tokens": 20,
                "output_tokens": 5,
            },
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def test_post_messages_api_shape_and_usage() -> None:
    pytest.importorskip("httpx")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Messages)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        completion = post_messages_api(
            api_base=f"http://{host}:{port}/v1",
            api_key="local",
            model="claude-haiku-5-5",
            messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
            tools=[BASH],
            timeout=30,
            extra_body={"max_tokens": 2048, "reasoning_effort": "none"},
        )
    finally:
        server.shutdown()
        server.server_close()

    body = _Messages.seen["body"]
    assert _Messages.seen["path"] == "/v1/messages"
    assert _Messages.seen["headers"].get("anthropic-version") == "2023-06-01"
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["tools"][0]["input_schema"]["properties"]["command"]["type"] == "string"
    assert body["max_tokens"] == 2048
    assert "reasoning_effort" not in body
    message = completion.choices[0].message
    assert message.tool_calls and message.tool_calls[0].function.name == "bash"
    assert message.tool_calls[0].function.arguments == '{"command": "ls"}'
    usage = completion.usage
    assert usage is not None
    assert usage.prompt_tokens == 1030
    assert usage.completion_tokens == 5


class _MessagesStream(BaseHTTPRequestHandler):
    seen: dict[str, Any] = {}

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _MessagesStream.seen = {"path": self.path, "body": body}
        events = [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_s1",
                    "model": body.get("model"),
                    "role": "assistant",
                    "content": [],
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 1000,
                        "cache_creation_input_tokens": 20,
                        "output_tokens": 1,
                    },
                },
            },
            {"type": "ping"},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "calling"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "bash", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"command": '},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '"ls"}'},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 5},
            },
            {"type": "message_stop"},
        ]
        chunks = [f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events]
        data = "".join(chunks).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def test_post_messages_api_stream_assembles_and_maps_usage() -> None:
    pytest.importorskip("httpx")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MessagesStream)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        completion = post_messages_api(
            api_base=f"http://{host}:{port}/v1",
            api_key="local",
            model="claude-haiku-5-5",
            messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
            tools=[BASH],
            timeout=30,
            extra_body={"max_tokens": 2048},
            stream=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert _MessagesStream.seen["body"]["stream"] is True
    assert _MessagesStream.seen["path"] == "/v1/messages"
    message = completion.choices[0].message
    assert completion.choices[0].finish_reason == "tool_calls"
    assert message.content == "calling"
    assert message.tool_calls and message.tool_calls[0].function.name == "bash"
    assert message.tool_calls[0].function.arguments == '{"command": "ls"}'
    usage = completion.usage
    assert usage is not None
    assert usage.prompt_tokens == 1030
    assert usage.completion_tokens == 5
    assert usage.prompt_tokens_details.cached_tokens == 1000


class _MessagesStreamError(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 — http.server API
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        event = {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        data = f"event: error\ndata: {json.dumps(event)}\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def test_stream_error_event_is_transport_stall() -> None:
    pytest.importorskip("httpx")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MessagesStreamError)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        with pytest.raises(TransportStall):
            post_messages_api(
                api_base=f"http://{host}:{port}/v1",
                api_key="local",
                model="claude-haiku-5-5",
                messages=[{"role": "user", "content": "hi"}],
                timeout=30,
                stream=True,
            )
    finally:
        server.shutdown()
        server.server_close()


class _MessagesStreamEmpty(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 — http.server API
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        event = {
            "type": "message_start",
            "message": {"id": "msg_e", "model": "claude-haiku-5-5", "usage": {"input_tokens": 5}},
        }
        stop = {"type": "message_stop"}
        data = f"event: message_start\ndata: {json.dumps(event)}\n\n"
        data += f"event: message_stop\ndata: {json.dumps(stop)}\n\n"
        raw = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def test_empty_stream_is_transport_stall() -> None:
    pytest.importorskip("httpx")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MessagesStreamEmpty)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        with pytest.raises(TransportStall, match="messages_stream_empty"):
            post_messages_api(
                api_base=f"http://{host}:{port}/v1",
                api_key="local",
                model="claude-haiku-5-5",
                messages=[{"role": "user", "content": "hi"}],
                timeout=30,
                stream=True,
            )
    finally:
        server.shutdown()
        server.server_close()


def _sse_lines(events: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for event in events:
        out.append(f"event: {event['type']}")
        out.append(f"data: {json.dumps(event)}")
        out.append("")
    return out


def test_assemble_messages_requires_message_stop() -> None:
    lines = _sse_lines(
        [
            {"type": "message_start", "message": {"id": "msg_trunc", "model": "claude"}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "partial answer"},
            },
        ]
    )
    with pytest.raises(TransportStall, match="messages_stream_incomplete"):
        assemble_messages_from_lines(lines)


@pytest.mark.parametrize(
    ("partial_json", "match"),
    [
        ('{"command": "ls', "messages_stream_tool_json_invalid"),
        ("[1, 2]", "messages_stream_tool_input_not_object"),
        ('"plain"', "messages_stream_tool_input_not_object"),
    ],
)
def test_assemble_messages_rejects_bad_tool_json(partial_json: str, match: str) -> None:
    lines = _sse_lines(
        [
            {"type": "message_start", "message": {"id": "msg_bad_tool", "model": "claude"}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "t1", "name": "bash", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": partial_json},
            },
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
            {"type": "message_stop"},
        ]
    )
    with pytest.raises(TransportStall, match=match):
        assemble_messages_from_lines(lines)


@pytest.mark.parametrize("deltas", [[], [""], ["   "]])
def test_assemble_messages_allows_zero_arg_tool_and_thinking_blocks(deltas: list[str]) -> None:
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": {"id": "msg_ok", "model": "claude"}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "plan"},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "signature_delta", "signature": "sig_abc"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "redacted_thinking", "data": "opaque"},
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "content_block_start",
            "index": 2,
            "content_block": {"type": "tool_use", "id": "toolu_0", "name": "noop", "input": {}},
        },
        *[
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": piece},
            }
            for piece in deltas
        ],
        {"type": "content_block_stop", "index": 2},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
        {"type": "message_stop"},
    ]
    assembled = assemble_messages_from_lines(_sse_lines(events))
    content = assembled["content"]
    assert isinstance(content, list)
    assert [b["type"] for b in content] == ["thinking", "redacted_thinking", "tool_use"]
    assert content[0] == {"type": "thinking", "thinking": "plan", "signature": "sig_abc"}
    assert content[1] == {"type": "redacted_thinking", "data": "opaque"}
    assert content[2] == {"type": "tool_use", "id": "toolu_0", "name": "noop", "input": {}}
    text, thought, calls = parse_anthropic_content(content)
    assert text == ""
    assert thought == "plan"
    assert calls == ({"id": "toolu_0", "name": "noop", "arguments": {}},)


def test_assemble_messages_thinking_only_stream_is_empty() -> None:
    lines = _sse_lines(
        [
            {"type": "message_start", "message": {"id": "msg_think_only", "model": "claude"}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "only thought"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "sig"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "redacted_thinking", "data": "opaque"},
            },
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ]
    )
    with pytest.raises(TransportStall, match="messages_stream_empty"):
        assemble_messages_from_lines(lines)
