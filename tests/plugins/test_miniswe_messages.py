"""miniswe Anthropic Messages path: conversion, cache_control, usage mapping."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_SRC = ROOT / "plugins" / "miniswe" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from miniswe_plugin.llm_client import (  # noqa: E402
    _anthropic_tools,
    convert_chat_messages_to_anthropic,
    post_messages_api,
)

BASH = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "run a command",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
    },
}


def test_conversion_keeps_tool_round_trip_and_cache_breakpoints() -> None:
    system, turns = convert_chat_messages_to_anthropic(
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
        ]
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
    tools = _anthropic_tools([BASH])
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
