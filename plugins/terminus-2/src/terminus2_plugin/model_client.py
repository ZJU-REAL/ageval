"""Parent-side model HTTP for terminus-2. Thin adapter over ``http_transport``."""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any

from ageval.model import API_CHAT, API_RESPONSES, ModelConfigError, ModelSpec
from ageval.model.errors import TransportStall, http_status_is_config_error
from ageval.model.wire import chat_body, responses_body
from ageval.plugins.http_transport.sse import exchange_json
from ageval.plugins.http_transport.sse_openai import chat_text_and_calls, responses_text_and_calls
from ageval.plugins.http_transport.stall_watch import (
    exchange_ceiling,
    run_with_stall_retry,
)
from ageval.plugins.http_transport.stall_watch import transport_clocks as _transport_clocks
from ageval.plugins.http_transport.usage import extract_token_counts
from ageval.runtime.upstream_stall import current_stall


class TransportFailure(TransportStall):
    """Retryable model HTTP failure. The code is the stable name."""

    def __init__(self, code: str) -> None:
        super().__init__(code, kind="transport")
        self.code = code


class StallExhausted(Exception):
    """The parent stall budget ended on a transport failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    usage: dict[str, int]


def transport_clocks(spec: ModelSpec) -> tuple[float, float]:
    """``(http_timeout, watchdog)`` from the shared clock table."""
    return _transport_clocks(spec, prefix="terminus2")


def complete(
    messages: list[dict[str, Any]],
    *,
    spec: ModelSpec,
    api_key: str | None,
    base_url: str,
    invoke_timeout: float,
) -> ModelReply:
    """POST one turn. Transport failures use the current stall; config errors do not."""
    return run_with_stall_retry(
        lambda: _once(
            messages,
            spec=spec,
            api_key=api_key,
            base_url=base_url,
            invoke_timeout=invoke_timeout,
        ),
        stall=current_stall(),
        retryable_types=(TransportFailure,),
        failure_reason=lambda exc: exc.code if isinstance(exc, TransportFailure) else str(exc),
        exhausted_factory=StallExhausted,
    )


def _once(
    messages: list[dict[str, Any]],
    *,
    spec: ModelSpec,
    api_key: str | None,
    base_url: str,
    invoke_timeout: float,
) -> ModelReply:
    http_timeout, watchdog = transport_clocks(spec)
    payload = _payload(messages, spec)
    url = _endpoint(base_url, spec.api)
    total_timeout, watchdog_ceiling = exchange_ceiling(watchdog, invoke_timeout)
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    kind, found = exchange_json(
        request,
        http_timeout=http_timeout,
        total_timeout=total_timeout,
        watchdog_ceiling=watchdog_ceiling,
        http_error_limit=400,
        thread_name="terminus-2-http",
    )
    raw = _unwrap_exchange(kind, found)
    text = (
        responses_text_and_calls(raw)[0]
        if spec.api == API_RESPONSES
        else chat_text_and_calls(raw, fallback_dump=False)[0]
    )
    return ModelReply(text=text, usage=extract_token_counts(raw))


def _unwrap_exchange(kind: str, found: Any) -> dict[str, Any]:
    if kind == "watchdog" or (kind == "transport" and found == "TimeoutError"):
        raise TransportFailure("terminus2_watchdog")
    if kind == "http":
        assert isinstance(found, dict)
        code = int(found["http_code"])
        if http_status_is_config_error(code):
            raise ModelConfigError(f"terminus2_http_{code}")
        raise TransportFailure(f"terminus2_http_{code}")
    if kind == "protocol":
        raise TransportFailure("terminus2_bad_json")
    if kind == "transport":
        raise TransportFailure(f"terminus2_transport:{found}")
    if not isinstance(found, dict):
        raise TransportFailure("terminus2_bad_json")
    return found


def _payload(messages: list[dict[str, Any]], spec: ModelSpec) -> dict[str, object]:
    if spec.api == API_RESPONSES:
        body: dict[str, object] = {"model": spec.id, "input": _responses_input(messages)}
        wire = responses_body(spec)
    elif spec.api == API_CHAT:
        body = {"model": spec.id, "messages": messages}
        wire = chat_body(spec)
    else:
        raise ModelConfigError(f"terminus2_api_invalid:{spec.api!r}")
    wire.pop("timeout", None)
    body.update(wire)
    return body


def _responses_input(messages: list[dict[str, Any]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for message in messages:
        role = str(message.get("role") or "user")
        if role not in {"system", "user", "assistant", "developer"}:
            role = "user"
        out.append(
            {
                "role": role,
                "content": [{"type": "input_text", "text": str(message.get("content") or "")}],
            }
        )
    return out


def _endpoint(base_url: str, api: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ModelConfigError("terminus2_base_url_missing")
    return f"{base}/responses" if api == API_RESPONSES else f"{base}/chat/completions"


__all__ = [
    "ModelReply",
    "StallExhausted",
    "TransportFailure",
    "complete",
    "transport_clocks",
]
