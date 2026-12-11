"""Thin miniswe LLM HTTP adapter over :mod:`ageval.plugins.http_transport`.

Bypasses LiteLLM's cached keep-alive HTTP pools with ephemeral ``Connection: close``
httpx clients, scoped in-flight socket tracking, and shared SSE/error/idle logic.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable
from typing import Any

from ageval.evidence.activity import chat_messages_for_wire
from ageval.model.errors import TransportStall
from ageval.plugins import http_transport as _ht

_RESERVED_KWARGS = frozenset(
    {"api_key", "api_base", "drop_params", "timeout", "request_timeout", "extra_headers", "client"}
)
_RESPONSES_SKIP = frozenset(
    {"model", "input", "tools", "api_key", "api_base", "timeout", "drop_params"}
)


def _install_tcp_maxseg_clamp() -> None:
    raw = os.environ.get("AGEVAL_TCP_MAXSEG", "").strip()
    if raw:
        with contextlib.suppress(ValueError):
            _ht.install_tcp_maxseg_clamp(int(raw))


_install_tcp_maxseg_clamp()

# Re-exported transport primitives used by stall.py and tests.
close_llm_client = _ht.close_http_client
current_inflight_scope = _ht.current_inflight_scope
inflight_scope = _ht.inflight_scope
pop_in_flight_clients = _ht.pop_in_flight_clients
raise_for_http_status = _ht.raise_for_http_status
sanitize_responses_input = _ht.sanitize_responses_input
unregister_in_flight_client = _ht.unregister_in_flight_client
assemble_chat_completion_from_stream = _ht.assemble_chat_completion_from_chunks
_iter_httpx_pools = _ht.iter_httpx_pools
_chunk_resets_content_idle = _ht.chunk_resets_content_idle
_TRANSPORT_STALL = TransportStall


def register_in_flight_client(client: Any) -> None:
    _ht.register_in_flight_client(client, abandoned_message="miniswe_query_abandoned")


def kill_in_flight_llm_clients(scope: int | None = None) -> None:
    for client in pop_in_flight_clients(scope=scope):
        close_llm_client(client)


def recycle_llm_clients(scope: int | None = None) -> None:
    """Drop this query's in-flight sockets, then flush LiteLLM's client cache."""
    kill_in_flight_llm_clients(scope=scope)
    _ht.flush_litellm_cache(close_llm_client)


def http_timeout_seconds(timeout: float | None) -> float:
    return _ht.http_timeout_seconds(timeout, prefix="miniswe")


def client_timeout(timeout: float | None) -> tuple[Any, float]:
    return _ht.client_timeout(timeout, prefix="miniswe")


def make_ephemeral_openai_client(
    *, api_key: str | None, api_base: str | None, timeout: float | None
) -> Any:
    return _ht.make_ephemeral_openai_client(
        api_key=api_key, api_base=api_base, timeout=timeout, prefix="miniswe"
    )


def uses_openai_http_client(model_name: str | None) -> bool:
    name = (model_name or "").strip().lower()
    if not name or name.startswith(("anthropic/", "bedrock/")):
        return False
    return name.startswith(("openai/", "azure/")) or "/" not in name


def chat_model_for_openai_compat_gateway(model_name: str | None) -> str:
    text = (model_name or "").strip()
    if not text:
        return text
    lower = text.lower()
    if lower.startswith(("openai/", "azure/")):
        return text
    if lower.startswith(("anthropic/", "bedrock/")) or (
        "/" not in text and lower.startswith("claude")
    ):
        return f"openai/{text}"
    return text


def wire_model_name(model_name: str) -> str:
    text = (model_name or "").strip()
    return (text.split("/", 1)[1] or text) if "/" in text else text


def responses_url(api_base: str | None) -> str:
    return _ht.endpoint_url(api_base, "responses", label="responses_url")


def chat_completions_url(api_base: str | None) -> str:
    return _ht.endpoint_url(api_base, "chat/completions", label="chat_completions_url")


def messages_url(api_base: str | None) -> str:
    return _ht.endpoint_url(api_base, "messages", label="messages_url")


def _anthropic_tools(tools: Any) -> list[dict[str, object]] | None:
    if not isinstance(tools, list) or not tools:
        return None
    return _ht.anthropic_tools(tools, include_empty_description=True) or None


def convert_chat_messages_to_anthropic(
    messages: Any, *, use_cache: bool = True
) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
    return _ht.convert_messages_to_anthropic(messages, use_cache=use_cache, merge_consecutive=True)


def _chat_stream_enabled(explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get("AGEVAL_MINISWE_CHAT_STREAM") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


class DirectResponsesResult:
    """Minimal Responses object for ``LitellmResponseModel.query`` parsers."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        self.output = data.get("output") if isinstance(data.get("output"), list) else []
        for key, value in data.items():
            if key != "output":
                setattr(self, key, value)

    def model_dump(self, mode: str = "python", **_kwargs: Any) -> dict[str, Any]:
        del mode
        return dict(self._data)

    def model_dump_json(self, **_kwargs: Any) -> str:
        return json.dumps(self._data)


def _run_ephemeral[T](timeout: float | None, fn: Callable[[Any, float], T]) -> T:
    client, timeout_s = _ht.make_ephemeral_httpx_client(timeout, prefix="miniswe")
    register_in_flight_client(client)
    try:
        return fn(client, timeout_s)
    except Exception as exc:  # noqa: BLE001 — reraise_httpx_transport always raises
        _ht.reraise_httpx_transport(exc)
    finally:
        unregister_in_flight_client(client)
        close_llm_client(client)


def post_responses_api(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    input: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
) -> DirectResponsesResult:
    """POST ``/v1/responses`` with an ephemeral no-keepalive httpx client."""
    url = responses_url(api_base)
    payload: dict[str, Any] = {
        "model": wire_model_name(model),
        "input": sanitize_responses_input(input),
    }
    if tools is not None:
        payload["tools"] = tools
    if extra_body:
        payload.update({k: v for k, v in extra_body.items() if k not in _RESPONSES_SKIP})
    headers = _ht.build_bearer_headers(api_key, extra_headers)
    body = json.dumps(payload).encode("utf-8")
    return _run_ephemeral(
        timeout,
        lambda client, _t: DirectResponsesResult(
            _ht.httpx_post_json(client, url, headers, body, prefix="responses_http")
        ),
    )


def post_messages_api(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
    stream: bool = False,
    prompt_cache: bool = True,
) -> Any:
    """POST ``{api_base}/messages`` (Anthropic native) and return a ChatCompletion."""
    url = messages_url(api_base)
    wire_model = wire_model_name(model)
    payload = _ht.build_anthropic_messages_payload(
        model=wire_model,
        messages=messages,
        tools=tools,
        extra_body=extra_body,
        stream=stream,
        prompt_cache=prompt_cache,
    )
    headers = _ht.build_bearer_headers(
        api_key, extra_headers, base={"anthropic-version": "2023-06-01"}
    )
    body = json.dumps(payload).encode("utf-8")

    def _call(client: Any, _t: float) -> Any:
        data = (
            _ht.httpx_stream_messages_sse(client, url, headers, body)
            if stream
            else _ht.httpx_post_json(client, url, headers, body, prefix="messages_http")
        )
        return _ht.anthropic_response_to_chat_completion(data, wire_model)

    return _run_ephemeral(timeout, _call)


def post_chat_completions(
    *,
    api_base: str | None,
    api_key: str | None,
    model: str,
    messages: Any,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    extra_headers: dict[str, str] | None = None,
    extra_body: dict[str, Any] | None = None,
    stream: bool | None = None,
    sse_dump_dir: str | None = None,
) -> Any:
    """POST ``/v1/chat/completions`` (SSE default) with an ephemeral httpx client."""
    from openai.types.chat import ChatCompletion

    url = chat_completions_url(api_base)
    use_stream = _chat_stream_enabled(stream)
    if stream is None and isinstance(extra_body, dict) and "stream" in extra_body:
        use_stream = bool(extra_body.get("stream"))
    payload = _ht.build_openai_chat_payload(
        model=wire_model_name(model),
        messages=chat_messages_for_wire(messages),
        tools=tools,
        extra_body=extra_body,
        stream=use_stream,
    )
    headers = _ht.build_bearer_headers(api_key, extra_headers)
    secrets = (api_key,) if api_key else ()
    body = json.dumps(payload).encode("utf-8")

    def _call(client: Any, timeout_s: float) -> Any:
        if not use_stream:
            data = _ht.httpx_post_json(client, url, headers, body, prefix="chat_http")
            if data.get("error") and not data.get("choices"):
                _ht.raise_stream_error("chat_http_body_error", data, sentinels=secrets)
            return ChatCompletion.model_validate(data)
        data = _ht.httpx_stream_chat_sse(
            client,
            url,
            headers,
            body,
            timeout_s=timeout_s,
            close_client=close_llm_client,
            sentinels=secrets,
            sse_dump_dir=sse_dump_dir,
            on_ttfb=lambda t: print(
                f"miniswe_chat_stream_ttfb:{t:.3f}", file=sys.stderr, flush=True
            ),
        )
        return ChatCompletion.model_validate(data)

    return _run_ephemeral(timeout, _call)


def _bind_direct_query(
    model: Any,
    *,
    wire: str,
    load_tool: Callable[[], Any],
    poster: Callable[..., Any],
    messages_key: str,
    api_key: str | None,
    api_base: str | None,
    fixed: dict[str, Any],
) -> None:
    if not hasattr(model, "_query"):
        return
    model._ageval_wire = wire  # type: ignore[attr-defined]
    try:
        tool = load_tool()
    except ImportError:  # pragma: no cover
        return
    model_name = str(getattr(getattr(model, "config", None), "model_name", None) or "")
    model_kwargs = dict(getattr(getattr(model, "config", None), "model_kwargs", None) or {})

    def _query(messages: Any, **kwargs: Any) -> Any:
        del kwargs
        recycle_llm_clients()
        extra_headers = model_kwargs.get("extra_headers")
        headers = dict(extra_headers) if isinstance(extra_headers, dict) else None
        extra_body = {k: v for k, v in model_kwargs.items() if k not in _RESERVED_KWARGS}
        try:
            return poster(
                api_base=api_base or model_kwargs.get("api_base"),
                api_key=api_key or model_kwargs.get("api_key"),
                model=model_name,
                tools=[tool],
                extra_headers=headers,
                extra_body=extra_body or None,
                **{messages_key: messages},
                **fixed,
            )
        finally:
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]


def _load_bash_tool() -> Any:
    from minisweagent.models.utils.actions_toolcall import BASH_TOOL

    return BASH_TOOL


def _load_responses_bash_tool() -> Any:
    from minisweagent.models.utils.actions_toolcall_response import BASH_TOOL_RESPONSE_API

    return BASH_TOOL_RESPONSE_API


def bind_direct_completion_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    stream: bool | None = None,
    sse_dump_dir: str | None = None,
) -> None:
    _bind_direct_query(
        model,
        wire="chat",
        load_tool=_load_bash_tool,
        poster=post_chat_completions,
        messages_key="messages",
        api_key=api_key,
        api_base=api_base,
        fixed={"timeout": timeout, "stream": stream, "sse_dump_dir": sse_dump_dir},
    )


def bind_direct_messages_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    stream: bool | None = None,
    prompt_cache: bool = True,
) -> None:
    _bind_direct_query(
        model,
        wire="chat",
        load_tool=_load_bash_tool,
        poster=post_messages_api,
        messages_key="messages",
        api_key=api_key,
        api_base=api_base,
        fixed={"timeout": timeout, "stream": bool(stream), "prompt_cache": prompt_cache},
    )


def bind_direct_responses_client(
    model: Any, *, api_key: str | None, api_base: str | None, timeout: float | None
) -> None:
    _bind_direct_query(
        model,
        wire="responses",
        load_tool=_load_responses_bash_tool,
        poster=post_responses_api,
        messages_key="input",
        api_key=api_key,
        api_base=api_base,
        fixed={"timeout": timeout},
    )


def bind_ephemeral_completion_client(
    model: Any,
    *,
    api_key: str | None,
    api_base: str | None,
    timeout: float | None,
    pass_client: bool = True,
) -> None:
    if not hasattr(model, "_query"):
        return
    orig = model._query

    def _query(messages: Any, **kwargs: Any) -> Any:
        recycle_llm_clients()
        call_kwargs = {**kwargs, "timeout": http_timeout_seconds(timeout)}
        if not pass_client:
            try:
                return orig(messages, **call_kwargs)
            finally:
                recycle_llm_clients()
        client = make_ephemeral_openai_client(api_key=api_key, api_base=api_base, timeout=timeout)
        register_in_flight_client(client)
        try:
            return orig(messages, client=client, **call_kwargs)
        finally:
            unregister_in_flight_client(client)
            close_llm_client(client)
            recycle_llm_clients()

    model._query = _query  # type: ignore[method-assign]
