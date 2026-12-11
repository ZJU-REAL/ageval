"""OpenAI-compatible HTTP executor (Chat Completions + Responses).

Thin adapter over :mod:`ageval.plugins.http_transport`. Profile may supply
``base_url`` and ``api_key`` (env locator name). Native ``tools=`` is first-class.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from ageval.model import ModelSpec, require_model_support, spec_from_factory
from ageval.model.errors import (
    ModelConfigError,
    ProtocolError,
    TransportStall,
    http_status_is_config_error,
)
from ageval.model.usage import LOST_ON_TIMEOUT, NOT_REPORTED, adopt_usage
from ageval.model.wire import chat_body, responses_body
from ageval.plugins.agent_result import AgentResult
from ageval.plugins.base import BaseExecutor
from ageval.plugins.contrib.openai_http.options import OpenAIHTTPOptions
from ageval.plugins.decorators import executor_plugin
from ageval.plugins.http_activity import (
    ModelTurnDeltaWriter,
    abort_model_turn,
    begin_model_turn,
    finish_model_turn,
    messages_for_turn,
)
from ageval.plugins.http_loopback import is_http_loopback
from ageval.plugins.http_transport import (
    ChatAssembler,
    ResponsesAssembler,
    StreamOutcome,
    StreamProgressJournal,
    StreamSnapshot,
    chat_text_and_calls,
    exchange_ceiling,
    exchange_json,
    exchange_sse,
    normalize_openai_tools,
    normalize_openai_usage,
    provider_error_from_body,
    redact_stream_events,
    responses_input_from_messages,
    responses_text_and_calls,
    responses_tools,
    write_exchange_artifacts,
)
from ageval.plugins.options import coerce_options, mapping_for_model
from ageval.runtime.clocks import clock_seconds

_DEFAULT_BASE = "https://api.openai.com/v1"
_DEFAULT_KEY_ENV = "OPENAI_API_KEY"
_DEFAULT_MODEL_ID = "gpt-4.1-mini"
_CORRELATION_KEYS = (
    "exchange_id",
    "x_client_request_id",
    "x_litellm_call_id",
    "x_request_id",
)


def _chat_messages(
    prompt: str, messages: Sequence[Mapping[str, Any]] | None
) -> list[dict[str, object]]:
    if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes)):
        out = [dict(item) for item in messages if isinstance(item, Mapping)]
        if out:
            return out
    return [{"role": "user", "content": prompt}]


@executor_plugin(priority=120, source="first-party")
class OpenAIHTTPExecutor(BaseExecutor):
    """HTTP executor for Chat Completions and Responses. No box."""

    kind = "openai-http"
    requires_environment = False
    supported_apis = frozenset({"chat", "responses"})
    supported_model_fields = frozenset(
        {"id", "api", "reasoning_effort", "timeout", "watchdog", "extra"}
    )
    extra_allowlist = frozenset({"provider"})
    concurrent_sessions = True
    Options = OpenAIHTTPOptions

    def __init__(
        self,
        *,
        options: Mapping[str, Any] | None = None,
        profile_id: str | None = None,
        model: Any = None,
        base_url: str | None = None,
        api_key: str | None = None,
        **_kwargs: Any,
    ) -> None:
        del profile_id
        self.base_url = base_url.strip() if isinstance(base_url, str) and base_url.strip() else None
        self.api_key_env = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        raw = mapping_for_model(options)
        spec = spec_from_factory(model, raw, default_id=_DEFAULT_MODEL_ID)
        self.supports_model(spec)
        self.bind_model(spec)
        self.options = (
            options
            if isinstance(options, OpenAIHTTPOptions)
            else coerce_options(OpenAIHTTPOptions, raw)
        )
        self._stream_meta: dict[str, object] = {}
        self._delta_writer: ModelTurnDeltaWriter | None = None
        self._stream_sentinels: tuple[str, ...] = ()
        self._activity_step: int | None = None

    @classmethod
    def supports_model(cls, spec: ModelSpec) -> None:
        require_model_support(
            spec,
            supported_apis=cls.supported_apis,
            supported_model_fields=cls.supported_model_fields,
            extra_allowlist=cls.extra_allowlist,
        )

    def bind_model(self, spec: ModelSpec) -> None:
        self.spec = spec
        self.model = spec.id
        self.api = spec.api
        self.reasoning_effort = spec.reasoning_effort
        self.http_timeout = clock_seconds("timeout", spec.timeout)
        self.watchdog = clock_seconds("watchdog", spec.watchdog)
        self.extra = dict(spec.extra)
        self._invoke_cancel = threading.Event()

    def close(self) -> None:
        self.cancel_invoke()

    def prepare_invoke(self) -> None:
        self._invoke_cancel.clear()

    def cancel_invoke(self) -> None:
        """Stop waiting on this process. Does not abort the remote provider."""
        self._invoke_cancel.set()

    def invoke(
        self,
        prompt: str,
        *,
        timeout: float = 60.0,
        collect_dir: str | None = None,
        redaction_sentinels: tuple[str, ...] | list[str] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        messages: Sequence[Mapping[str, Any]] | None = None,
    ) -> AgentResult:
        self._stream_sentinels = tuple(redaction_sentinels or ())
        messages = messages_for_turn(self, prompt, messages)
        self._stream_meta = {}
        self._delta_writer = None
        effort = self.reasoning_effort
        if self._invoke_cancel.is_set():
            return self._error_result(error="invoke_cancelled", effort=effort)
        key = os.environ.get(self.api_key_env or _DEFAULT_KEY_ENV, "")
        base = self.base_url or os.environ.get("AGEVAL_OPENAI_BASE_URL") or _DEFAULT_BASE
        loopback = is_http_loopback(base)
        if not key and not loopback:
            return self._error_result(error="missing_credential", effort=effort)
        from ageval.runtime.offline import is_offline_agent

        if is_offline_agent() and not loopback:
            return self._error_result(error="offline_forced", effort=effort)

        responses = self.api == "responses"
        url = f"{base.rstrip('/')}{'/responses' if responses else '/chat/completions'}"
        payload = self._payload(prompt, messages, tools, responses=responses)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        streamed = self.options.stream
        self._activity_step = begin_model_turn(self, prompt, messages)
        outcome: StreamOutcome | None = None
        try:
            if streamed:
                outcome = self._stream_exchange(
                    req, responses=responses, timeout=timeout, collect_dir=collect_dir
                )
                kind, found = outcome.kind, outcome.detail
                self._stream_meta = dict(outcome.metrics)
            else:
                total_timeout, watchdog_ceiling = exchange_ceiling(self.watchdog, timeout)
                kind, found = exchange_json(
                    req,
                    http_timeout=self.http_timeout,
                    total_timeout=total_timeout,
                    watchdog_ceiling=watchdog_ceiling,
                    cancel=self._invoke_cancel,
                    thread_name="openai-http",
                )
        except Exception:  # noqa: BLE001 — a transport crash still closes the model turn
            abort_model_turn(self, self._activity_step, reason="process_interrupted")
            self._activity_step = None
            raise

        snapshot = outcome.snapshot if outcome is not None else None
        if kind != "ok":
            return self._failure_result(
                kind=kind, found=found, effort=effort, streamed=streamed, snapshot=snapshot
            )
        return self._success_result(
            raw=found if isinstance(found, dict) else {},
            payload=payload,
            responses=responses,
            streamed=streamed,
            effort=effort,
            collect_dir=collect_dir,
            snapshot=snapshot,
        )

    def _failure_result(
        self,
        *,
        kind: str,
        found: Any,
        effort: str | None,
        streamed: bool,
        snapshot: StreamSnapshot | None,
    ) -> AgentResult:
        if kind == "http":
            assert isinstance(found, dict)
            code = int(found["http_code"])
            http_error = provider_error_from_body(found.get("http_body"), status_code=code)
            meta: dict[str, object] = {"http_error": http_error, "error_origin": "http"}
            if streamed:
                meta["answer_complete"] = False
            if http_status_is_config_error(code):
                meta["error_kind"] = ModelConfigError.kind
                msg = f"ModelConfigError:HTTPError:{code}"
                return self._error_result(
                    error=msg,
                    effort=effort,
                    metadata=meta,
                    repeatable=False,
                    failure=ModelConfigError(msg),
                )
            msg = f"HTTPError:{code}"
            return self._error_result(
                error=msg, effort=effort, metadata=meta, failure=TransportStall(msg, kind="http")
            )

        snap_text = snapshot.text if snapshot is not None else ""
        snap_events = _stream_error_events(snapshot) if snapshot is not None else ()
        snap_thought = snapshot.thought if snapshot is not None else None
        snap_stop = snapshot.stop_reason if snapshot is not None else None

        if kind == "cancelled":
            return self._error_result(
                error="invoke_cancelled",
                effort=effort,
                repeatable=False,
                text=snap_text,
                events=snap_events,
                thought=snap_thought,
                stop_reason=snap_stop,
                usage=_partial_usage(snapshot, timeout=False) if snapshot is not None else None,
                metadata=_stream_error_metadata(snapshot, fallback="cancelled")
                if streamed
                else None,
            )
        if kind == "watchdog":
            msg = f"TimeoutError:openai_http_watchdog:{self.watchdog:g}"
            return self._error_result(
                error=msg,
                effort=effort,
                failure=TransportStall(msg, kind="watchdog"),
                text=snap_text,
                events=snap_events,
                thought=snap_thought,
                stop_reason=snap_stop,
                usage=_partial_usage(snapshot, timeout=True) if snapshot is not None else None,
                metadata=_stream_error_metadata(snapshot, fallback="timeout") if streamed else None,
            )
        if kind == "protocol":
            msg = f"ProtocolError:{found}"
            return self._error_result(
                error=msg,
                effort=effort,
                failure=ProtocolError(msg, kind=str(found or "bad_json")),
                repeatable=False,
                text=snap_text,
                events=snap_events,
                thought=snap_thought,
                stop_reason=snap_stop,
                usage=_partial_usage(snapshot, timeout=False) if snapshot is not None else None,
                metadata=_stream_error_metadata(snapshot, fallback="parse") if streamed else None,
            )
        msg = str(found)
        timeout_kind = (
            msg if msg in {"stream_first_event_timeout", "stream_idle_timeout"} else "transport"
        )
        fallback = (
            "timeout"
            if timeout_kind in {"stream_first_event_timeout", "stream_idle_timeout"}
            else "transport"
        )
        return self._error_result(
            error=msg,
            effort=effort,
            failure=TransportStall(msg, kind=timeout_kind),
            text=snap_text,
            events=snap_events,
            thought=snap_thought,
            stop_reason=snap_stop,
            usage=_partial_usage(snapshot, timeout=True) if snapshot is not None else None,
            metadata=_stream_error_metadata(snapshot, fallback=fallback) if streamed else None,
        )

    def _success_result(
        self,
        *,
        raw: dict[str, Any],
        payload: Mapping[str, Any],
        responses: bool,
        streamed: bool,
        effort: str | None,
        collect_dir: str | None,
        snapshot: StreamSnapshot | None,
    ) -> AgentResult:
        text, thought, tool_calls = (
            responses_text_and_calls(raw) if responses else chat_text_and_calls(raw)
        )
        stop_reason = _stream_stop_reason(raw, responses) if streamed else None
        if streamed and not (text or "").strip() and not tool_calls:
            return self._error_result(
                error="ProtocolError:stream_empty_answer",
                effort=effort,
                failure=ProtocolError(
                    "ProtocolError:stream_empty_answer", kind="stream_empty_answer"
                ),
                repeatable=False,
                text=snapshot.text if snapshot is not None else "",
                events=_stream_error_events(snapshot) if snapshot is not None else (),
                thought=snapshot.thought if snapshot is not None else None,
                stop_reason=stop_reason,
                usage=_partial_usage(snapshot, timeout=False) if snapshot is not None else None,
                metadata=_stream_error_metadata(snapshot, fallback="parse"),
            )
        events = (
            list(snapshot.events) + _events("", tool_calls)
            if (streamed and snapshot is not None)
            else _events(thought, tool_calls)
        )
        if collect_dir:
            write_exchange_artifacts(collect_dir, payload, raw)
        usage, usage_extra = normalize_openai_usage(raw.get("usage"), response_id=raw.get("id"))
        meta_extra = {"stop_reason": stop_reason, "answer_complete": True} if streamed else None
        return self._seal_activity(
            AgentResult(
                model=self.model,
                text=(text or "")[-8000:],
                structured=_json_object(text),
                ok=True,
                error=None,
                events=tuple(events),
                tool_calls=tool_calls,
                usage=adopt_usage(usage),
                extra=usage_extra,
                metadata=self._meta(effort, actual=effort, extra=meta_extra),
            ),
            thought=thought or None,
            stop_reason=stop_reason,
        )

    def _payload(
        self,
        prompt: str,
        messages: Sequence[Mapping[str, Any]] | None,
        tools: Sequence[Mapping[str, Any]] | None,
        *,
        responses: bool,
    ) -> dict[str, object]:
        catalog = normalize_openai_tools(tools)
        if responses:
            payload: dict[str, object] = {
                "model": self.model,
                "input": responses_input_from_messages(prompt, messages),
            }
        else:
            payload = {
                "model": self.model,
                "messages": _chat_messages(prompt, messages),
                "temperature": 0,
            }
        if catalog:
            payload["tools"] = responses_tools(catalog) if responses else catalog
        wire = responses_body(self.spec) if responses else chat_body(self.spec)
        wire.pop("timeout", None)
        payload.update(wire)
        if self.options.omit_temperature:
            payload.pop("temperature", None)
        if self.options.max_tokens is not None:
            payload["max_output_tokens" if responses else "max_tokens"] = self.options.max_tokens
        if self.options.stream:
            payload["stream"] = True
            if not responses:
                payload["stream_options"] = {"include_usage": True}
        return payload

    def _stream_exchange(
        self,
        req: urllib.request.Request,
        *,
        responses: bool,
        timeout: float,
        collect_dir: str | None,
    ) -> StreamOutcome:
        total_timeout, watchdog_ceiling = exchange_ceiling(self.watchdog, timeout)
        writer = ModelTurnDeltaWriter(self, self._activity_step)
        self._delta_writer = writer
        consumer = ResponsesAssembler(writer) if responses else ChatAssembler(writer)
        journal = StreamProgressJournal(collect_dir)
        try:
            return exchange_sse(
                req,
                consumer=consumer,
                http_timeout=self.http_timeout,
                total_timeout=total_timeout,
                watchdog_ceiling=watchdog_ceiling,
                cancel=self._invoke_cancel,
                first_event_timeout=self.options.stream_first_event_timeout_seconds,
                idle_timeout=self.options.stream_idle_timeout_seconds,
                on_event=journal,
                exchange_id=journal.exchange_id,
            )
        finally:
            writer.close()
            journal.close()
            self._delta_writer = None

    def _error_result(
        self,
        *,
        error: str,
        effort: str | None,
        metadata: Mapping[str, object] | None = None,
        repeatable: bool = True,
        failure: BaseException | None = None,
        text: str = "",
        events: Sequence[Mapping[str, Any]] = (),
        thought: str | None = None,
        stop_reason: str | None = None,
        usage: Any = None,
    ) -> AgentResult:
        if usage is None:
            usage = LOST_ON_TIMEOUT if isinstance(failure, TransportStall) else NOT_REPORTED
        extra = dict(metadata) if metadata else {}
        if stop_reason is not None:
            extra["stop_reason"] = stop_reason
        return self._seal_activity(
            AgentResult(
                model=self.model,
                text=text,
                structured=None,
                ok=False,
                error=error,
                events=tuple(dict(item) for item in events),
                metadata=self._meta(effort, actual=None, extra=extra or None),
                repeatable=repeatable,
                failure=failure,
                usage=usage,
            ),
            thought=thought,
            stop_reason=stop_reason,
        )

    def _seal_activity(
        self,
        result: AgentResult,
        *,
        thought: str | None = None,
        stop_reason: str | None = None,
    ) -> AgentResult:
        if self.options.stream:
            result = replace(
                result, events=redact_stream_events(result.events, self._stream_sentinels)
            )
        step = self._activity_step
        self._activity_step = None
        return finish_model_turn(
            self,
            step if isinstance(step, int) else None,
            result,
            thought=thought,
            stop_reason=stop_reason,
        )

    def _meta(
        self,
        effort: str | None,
        *,
        actual: str | None,
        extra: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        meta: dict[str, object] = {
            "executor_kind": "openai-http",
            "api": self.api,
            "locked_reasoning_effort": effort,
            "actual_reasoning_effort": actual,
        }
        if self._stream_meta:
            meta.update(self._stream_meta)
            correlation = {
                key: meta.pop(key)
                for key in _CORRELATION_KEYS
                if isinstance(meta.get(key), str) and meta.get(key)
            }
            if correlation:
                meta["stream_correlation"] = correlation
        if extra:
            meta.update(extra)
        return meta


def _stream_error_metadata(snapshot: StreamSnapshot | None, *, fallback: str) -> dict[str, object]:
    details = (
        dict(snapshot.error_details) if snapshot is not None and snapshot.error_details else None
    )
    origin = fallback
    if details is not None:
        raw_origin = details.get("origin")
        if isinstance(raw_origin, str) and raw_origin:
            origin = raw_origin
    meta: dict[str, object] = {"answer_complete": False, "error_origin": origin}
    if details is not None:
        meta["stream_error"] = details
    return meta


def _stream_error_events(snapshot: StreamSnapshot) -> tuple[dict[str, object], ...]:
    events = [dict(item) for item in snapshot.events]
    events.extend(_events("", snapshot.tool_calls))
    return tuple(events)


def _partial_usage(snapshot: StreamSnapshot, *, timeout: bool) -> Any:
    usage, _extra = normalize_openai_usage(snapshot.usage)
    return adopt_usage(usage, timeout=timeout, partial=not timeout and usage is not None)


def _stream_stop_reason(raw: Mapping[str, Any], responses: bool) -> str:
    if responses:
        status = raw.get("status")
        return status if isinstance(status, str) and status else "completed"
    choices = raw.get("choices")
    if isinstance(choices, Sequence) and not isinstance(choices, (str, bytes)) and choices:
        first = choices[0]
        if isinstance(first, Mapping):
            reason = first.get("finish_reason")
            if isinstance(reason, str) and reason:
                return reason
    return "stop"


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        structured = json.loads(text) if text else None
    except json.JSONDecodeError:
        return None
    return structured if isinstance(structured, dict) else None


def _events(thought: str, tool_calls: tuple[dict[str, object], ...]) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    if thought:
        events.append(
            {
                "kind": "text",
                "channel": "thought",
                "text": thought[-8000:],
                "source": "openai-http",
            }
        )
    events.extend(
        {
            "kind": "tool",
            "phase": "start",
            "tool_call_id": call["id"],
            "function_name": call["name"],
            "title": call["name"],
            "args": call["arguments"],
            "status": "pending",
            "source": "openai-http",
        }
        for call in tool_calls
    )
    return events
