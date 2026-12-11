"""Focused unit tests for the shared ``ageval.plugins.http_transport`` package."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from ageval.model import ModelConfigError, ModelSpec
from ageval.model.errors import TransportStall
from ageval.plugins.http_transport.errors import (
    StreamProtocolError,
    dump_failed_stream,
    is_stream_error_chunk,
    provider_error_from_body,
    raise_for_http_status,
    raise_stream_error,
    redact_provider_text,
)
from ageval.plugins.http_transport.pool import (
    build_bearer_headers,
    endpoint_url,
    inflight_scope,
    install_tcp_maxseg_clamp,
    pop_in_flight_clients,
    register_in_flight_client,
)
from ageval.plugins.http_transport.sse import SSEDecoder, exchange_json
from ageval.plugins.http_transport.sse_anthropic import (
    MessagesAssembler,
    apply_adaptive_thinking,
    assemble_messages_from_lines,
    build_anthropic_messages_payload,
)
from ageval.plugins.http_transport.sse_openai import (
    ChatAssembler,
    ResponsesAssembler,
    assemble_chat_completion_from_chunks,
    build_openai_chat_payload,
    chunk_resets_content_idle,
    sanitize_responses_input,
)
from ageval.plugins.http_transport.stall_watch import (
    ContentIdleWatch,
    exchange_ceiling,
    run_with_stall_retry,
    transport_clocks,
)
from ageval.plugins.http_transport.usage import (
    extract_token_counts,
    normalize_anthropic_usage,
    normalize_openai_usage,
    sum_messages_usage,
)


def test_redact_provider_text_strips_urls_and_sentinels() -> None:
    secret = "super-secret-token-value-1234"
    out = redact_provider_text(
        f"failed calling https://api.example.com/v1?key={secret} with {secret}",
        sentinels=(secret,),
    )
    assert out is not None
    assert secret not in out
    assert "api.example.com" not in out
    assert "[REDACTED:url]" in out
    assert redact_provider_text("") is None
    assert redact_provider_text(123) is None


def test_error_classification_and_failure_dump(tmp_path: Path) -> None:
    assert is_stream_error_chunk({"error": {"message": "boom"}})
    assert is_stream_error_chunk({"type": "error"})
    assert is_stream_error_chunk({}, event="error")
    assert not is_stream_error_chunk({"choices": []})

    with pytest.raises(ModelConfigError, match="chat_http_400"):
        raise_for_http_status("chat_http", 400, "invalid model")
    with pytest.raises(TransportStall, match="chat_http_429"):
        raise_for_http_status("chat_http", 429, "rate limited")
    with pytest.raises(TransportStall, match="stream_err"):
        raise_stream_error("stream_err", {"error": {"status_code": 503, "message": "busy"}})
    with pytest.raises(ModelConfigError, match="stream_err"):
        raise_stream_error("stream_err", {"error": {"status_code": 401, "message": "bad key"}})

    details = provider_error_from_body('{"error": {"code": "bad_req"}}', status_code=400)
    assert details["origin"] == "http"
    assert details["status_code"] == 400
    assert details["code"] == "bad_req"

    secret = "secret-api-key-987654321"
    dump_failed_stream(str(tmp_path), "idle timeout", [f"data: {secret}"], sentinels=(secret,))
    files = list((tmp_path / "miniswe-sse-failures").glob("*.sse.txt"))
    assert len(files) == 1
    assert secret not in files[0].read_text(encoding="utf-8")


def test_usage_normalization_and_aggregation() -> None:
    usage, extra = normalize_openai_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 4},
            "completion_tokens_details": {"reasoning_tokens": 2},
            "cost": {"amount": 0.02, "currency": "USD"},
        },
        response_id="resp_1",
    )
    assert usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cached_tokens": 4,
        "cost_usd": 0.02,
    }
    assert extra == {"reasoning_tokens": 2, "total_tokens": 15, "id": "resp_1"}

    anth_usage, anth_extra = normalize_anthropic_usage(
        {"input_tokens": 8, "output_tokens": 3, "cache_read_input_tokens": 6},
        response_id="msg_1",
    )
    assert anth_usage == {"prompt_tokens": 8, "completion_tokens": 3, "cached_tokens": 6}
    assert anth_extra == {"id": "msg_1"}

    assert extract_token_counts({"usage": {"input_tokens": 7, "output_tokens": 2}}) == {
        "prompt_tokens": 7,
        "completion_tokens": 2,
    }
    assert sum_messages_usage(
        [
            {"extra": {"response": {"usage": {"prompt_tokens": 3, "completion_tokens": 1}}}},
            {"usage": {"input_tokens": 4, "output_tokens": 2}, "extra": {"cost": 0.05}},
        ]
    ) == {"prompt_tokens": 7, "completion_tokens": 3, "cost_usd": 0.05}


def test_clocks_ceiling_and_content_idle_watch() -> None:
    assert exchange_ceiling(180.0, 60.0) == (60.0, False)
    assert exchange_ceiling(30.0, 60.0) == (30.0, True)

    spec = ModelSpec(
        id="m", api="chat", reasoning_effort=None, timeout=45.0, watchdog=90.0, extra={}
    )
    assert transport_clocks(spec, prefix="test") == (45.0, 90.0)
    with pytest.raises(ModelConfigError, match="test_timeout_invalid"):
        transport_clocks(
            ModelSpec(
                id="m", api="chat", reasoning_effort=None, timeout=0, watchdog=None, extra={}
            ),
            prefix="test",
        )

    closed = threading.Event()
    watch = ContentIdleWatch(closed.set, 0.05)
    watch.start()
    assert closed.wait(1.0)
    watch.stop()
    assert watch.fired() is True

    closed2 = threading.Event()
    watch2 = ContentIdleWatch(closed2.set, 0.5)
    watch2.start()
    assert watch2.observe_open() is True
    watch2.touch()
    watch2.stop()
    assert not watch2.fired()
    assert not closed2.is_set()


def test_stall_retry_helper() -> None:
    class _FakeStall:
        disabled = False

        def __init__(self, limit: int) -> None:
            self.limit = limit
            self.failures: list[str] = []
            self.claimed = False
            self.resumed = False

        def claim(self) -> None:
            self.claimed = True

        def note_failure(self, reason: str) -> bool:
            self.failures.append(reason)
            return len(self.failures) <= self.limit

        def wait(self) -> None:
            return None

        def end_resumed(self) -> None:
            self.resumed = True

    calls = {"n": 0}
    stall = _FakeStall(limit=2)

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise TransportStall("transient", kind="transport")
        return "ok"

    assert (
        run_with_stall_retry(
            flaky,
            stall=stall,
            retryable_types=(TransportStall,),
            failure_reason=str,
            exhausted_factory=RuntimeError,
        )
        == "ok"
    )
    assert stall.claimed and stall.resumed and len(stall.failures) == 1

    exhausted_stall = _FakeStall(limit=0)
    with pytest.raises(RuntimeError, match="boom"):
        run_with_stall_retry(
            lambda: (_ for _ in ()).throw(TransportStall("boom", kind="transport")),
            stall=exhausted_stall,
            retryable_types=(TransportStall,),
            failure_reason=str,
            exhausted_factory=RuntimeError,
        )


def test_pool_scope_headers_urls_and_mss_noop() -> None:
    assert install_tcp_maxseg_clamp(None) is False
    assert install_tcp_maxseg_clamp(0) is False
    assert endpoint_url("https://api.example.com/v1/", "responses") == (
        "https://api.example.com/v1/responses"
    )
    with pytest.raises(ValueError, match="requires api_base"):
        endpoint_url("", "responses")

    headers = build_bearer_headers("tok", {"X-Test": "1"})
    assert headers["Authorization"] == "Bearer tok"
    assert headers["Connection"] == "close"
    assert headers["X-Test"] == "1"

    class _DummyClient:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    c1, c2 = _DummyClient(), _DummyClient()
    with inflight_scope() as scope:
        register_in_flight_client(c1)
        popped = pop_in_flight_clients(scope, abandon=True)
        assert popped == [c1]
        with pytest.raises(TransportStall, match="abandoned"):
            register_in_flight_client(c2)
        assert c2.closed is True


def test_sse_decoder_strict_eof_and_exchange_json() -> None:
    strict = SSEDecoder(strict_eof=True)
    with pytest.raises(StreamProtocolError, match="stream_unterminated_frame"):
        strict.feed(b"data: partial", final=True)

    lenient = SSEDecoder(strict_eof=False)
    assert lenient.feed(b": ping\r\ndata: hello\r\n\r\n", final=True) == ["hello"]
    assert lenient.comments == 1

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/slow":
                time.sleep(0.3)
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/ok",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        kind, found = exchange_json(req, http_timeout=2.0, total_timeout=2.0, watchdog_ceiling=True)
        assert kind == "ok" and found == {"ok": True}

        slow_req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/slow",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        kind, _ = exchange_json(
            slow_req, http_timeout=2.0, total_timeout=0.05, watchdog_ceiling=True
        )
        assert kind == "watchdog"
    finally:
        server.shutdown()
        server.server_close()


def test_openai_and_anthropic_wire_helpers() -> None:
    assert sanitize_responses_input([{"id": "x", "call_id": "c1", "phase": "p", "v": None}]) == [
        {"call_id": "c1"}
    ]
    assert chunk_resets_content_idle({"choices": [{"delta": {"content": "a"}}]}) is True
    assert chunk_resets_content_idle({"choices": [{"delta": {"role": "assistant"}}]}) is False

    chat_payload = build_openai_chat_payload(
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        extra_body={"temperature": 0, "api_key": "drop"},
        stream=True,
    )
    assert chat_payload["stream"] is True
    assert chat_payload["stream_options"] == {"include_usage": True}
    assert "api_key" not in chat_payload

    assembled = assemble_chat_completion_from_chunks(
        [
            {"id": "c1", "choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]},
        ]
    )
    assert assembled["choices"][0]["message"]["content"] == "hi"

    chat_asm = ChatAssembler()
    chat_asm.feed(
        json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}), at="t"
    )
    chat_asm.feed("[DONE]", at="t")
    assert chat_asm.finish()["choices"][0]["message"]["content"] == "ok"  # type: ignore[index]

    resp_asm = ResponsesAssembler()
    resp_asm.feed(
        json.dumps({"type": "response.output_text.delta", "output_index": 0, "delta": "hi"}), at="t"
    )
    resp_asm.feed(
        json.dumps({"type": "response.completed", "response": {"status": "completed"}}), at="t"
    )
    assert resp_asm.finish()["output_text"] == "hi"

    body: dict[str, Any] = {}
    apply_adaptive_thinking(body, "high")
    assert body == {"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}}

    anth_payload = build_anthropic_messages_payload(
        model="claude",
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        extra_body={"reasoning_effort": "medium"},
        stream=True,
        prompt_cache=True,
    )
    assert anth_payload["thinking"] == {"type": "adaptive"}
    assert anth_payload["output_config"] == {"effort": "medium"}
    assert anth_payload["stream"] is True

    msg_asm = MessagesAssembler()
    for frame in (
        {
            "type": "message_start",
            "message": {"id": "m1", "content": [], "usage": {"input_tokens": 2}},
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "hello"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ):
        msg_asm.feed(json.dumps(frame), at="t")
    doc = msg_asm.finish()
    assert doc["content"] == [{"type": "text", "text": "hello"}]
    assert doc.get("usage") == {"input_tokens": 2, "output_tokens": 3}

    lines_doc = assemble_messages_from_lines(
        [
            "data: "
            + json.dumps(
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}}
            ),
            "data: "
            + json.dumps(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "ok"},
                }
            ),
            'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}',
        ]
    )
    assert lines_doc["content"] == [{"type": "text", "text": "ok"}]
