"""Anthropic Messages HTTP executor.

Thin adapter over :mod:`ageval.plugins.http_transport`. SDK ``tools=`` /
``messages=`` stay OpenAI-shaped; this module translates at the executor boundary.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from ageval.evidence.activity_scope import ActivityScope
from ageval.model import ModelSpec, require_model_support, spec_from_factory
from ageval.model.errors import (
    ModelConfigError,
    ProtocolError,
    TransportStall,
    http_status_is_config_error,
)
from ageval.model.usage import LOST_ON_TIMEOUT, adopt_usage
from ageval.plugins.agent_result import AgentResult
from ageval.plugins.base import BaseExecutor
from ageval.plugins.contrib.anthropic_http.options import AnthropicHTTPOptions
from ageval.plugins.decorators import executor_plugin
from ageval.plugins.http_activity import (
    _usage_dict,
    abort_model_turn,
    begin_model_turn,
    finish_model_turn,
    messages_for_turn,
)
from ageval.plugins.http_loopback import is_http_loopback
from ageval.plugins.http_transport import (
    MessagesAssembler,
    StreamOutcome,
    StreamProgressJournal,
    TextEvent,
    anthropic_tools,
    convert_messages_to_anthropic,
    exchange_ceiling,
    exchange_json,
    exchange_sse,
    normalize_anthropic_usage,
    parse_anthropic_content,
    write_exchange_artifacts,
)
from ageval.plugins.options import coerce_options, mapping_for_model
from ageval.runtime.clocks import clock_seconds

_DEFAULT_BASE = "https://api.anthropic.com/v1"
_DEFAULT_KEY_ENV = "ANTHROPIC_API_KEY"
_DEFAULT_MODEL_ID = "claude-sonnet-4-6"
_SOURCE = "anthropic-http"


def anthropic_messages(
    prompt: str, messages: Sequence[Mapping[str, Any]] | None
) -> tuple[str | None, list[dict[str, Any]]]:
    """OpenAI-shaped history -> Anthropic ``(system, messages)``."""
    system, turns = convert_messages_to_anthropic(messages, prompt=prompt)
    return system if isinstance(system, str) else None, turns


@executor_plugin(priority=120, source="first-party")
class AnthropicHTTPExecutor(BaseExecutor):
    """Messages API executor. No box. Thinking travels in ``extra.thinking``."""

    kind = "anthropic-http"
    requires_environment = False
    supported_apis = frozenset({"chat"})
    supported_model_fields = frozenset({"id", "api", "timeout", "watchdog", "extra"})
    extra_allowlist = frozenset({"thinking", "output_config"})
    Options = AnthropicHTTPOptions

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
        parsed = (
            options
            if isinstance(options, AnthropicHTTPOptions)
            else coerce_options(AnthropicHTTPOptions, raw)
        )
        self.options = cast(AnthropicHTTPOptions, parsed)
        self.max_tokens = parsed.max_tokens
        self.anthropic_version = parsed.anthropic_version
        self._stream_events: list[TextEvent] = []
        self._stream_meta: dict[str, object] = {}
        self._stream_partial_usage: dict[str, object] = {}
        self._stream_abort: Callable[[], None] | None = None
        self._activity_step: int | None = None
        self._invoke_cancel = threading.Event()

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
        self.http_timeout = clock_seconds("timeout", spec.timeout)
        self.watchdog = clock_seconds("watchdog", spec.watchdog)
        self.extra = dict(spec.extra)

    def close(self) -> None:
        self.cancel_invoke()

    def prepare_invoke(self) -> None:
        self._invoke_cancel.clear()

    def cancel_invoke(self) -> None:
        self._invoke_cancel.set()
        if self._stream_abort is not None:
            self._stream_abort()

    def _seal_turn(self, **kwargs: Any) -> AgentResult:
        if self.options.stream:
            metadata = dict(self._stream_meta)
            metadata.update(kwargs.get("metadata") or {})
            if metadata:
                kwargs["metadata"] = metadata
            if (
                not kwargs.get("ok")
                and kwargs.get("error") != "model_refusal"
                and self._stream_partial_usage
            ):
                partial_usage, _ = normalize_anthropic_usage(self._stream_partial_usage)
                kwargs["usage"] = adopt_usage(partial_usage, partial=True)
            kwargs["events"] = tuple(self._stream_events) + tuple(kwargs.get("events") or ())
        result = AgentResult(**kwargs)
        step = self._activity_step
        self._activity_step = None
        scope = getattr(self, "activity", None)
        if self.options.stream and isinstance(scope, ActivityScope) and isinstance(step, int):
            thought = "".join(
                e["text"] for e in self._stream_events if e.get("channel") == "thought"
            )
            assistant = "".join(
                e["text"] for e in self._stream_events if e.get("channel") == "assistant"
            )
            if result.ok:
                scope.record_model_turn_completed(
                    step,
                    assistant_text=result.text,
                    thought=thought,
                    tool_calls=list(result.tool_calls),
                    usage=_usage_dict(result.usage),
                    stop_reason=cast(str | None, self._stream_meta.get("stop_reason")),
                )
            else:
                scope.record_model_turn_aborted(
                    step,
                    partial_text=assistant,
                    partial_thought=thought,
                    reason=str(result.error or "stream_failed"),
                )
            return result
        return finish_model_turn(self, step if isinstance(step, int) else None, result)

    def _set_stream_abort(self, abort_fn: Callable[[], None] | None) -> None:
        self._stream_abort = abort_fn

    def _stream_exchange(
        self,
        req: urllib.request.Request,
        *,
        timeout: float,
        collect_dir: str | None,
        sentinels: tuple[str, ...],
    ) -> StreamOutcome:
        total_timeout, watchdog_ceiling = exchange_ceiling(self.watchdog, timeout)
        assembler = MessagesAssembler(source=_SOURCE, redaction_sentinels=sentinels)
        journal = StreamProgressJournal(collect_dir)
        last_activity_write = 0.0

        def on_progress(force: bool) -> None:
            nonlocal last_activity_write
            stamp = time.monotonic()
            if not force and stamp - last_activity_write < 0.25:
                return
            last_activity_write = stamp
            scope = getattr(self, "activity", None)
            step = self._activity_step
            if not isinstance(scope, ActivityScope) or not isinstance(step, int):
                return
            identity = f"mt_{scope.invoke_request_id}_{step}"
            old = next(
                (
                    row
                    for row in reversed(scope.log.records)
                    if row.request_id == identity and row.status == "in_flight"
                ),
                None,
            )
            if old is None:
                return
            payload = dict(old.payload)
            payload["partial_text"] = "".join(
                e["text"] for e in assembler.events if e["channel"] == "assistant"
            )
            payload["partial_thought"] = "".join(
                e["text"] for e in assembler.events if e["channel"] == "thought"
            )
            payload["stream_event_count"] = len(assembler.events)
            payload["partial_tool_calls"] = assembler.partial_tool_calls()
            scope.log.append(
                request_id=identity, kind="model_turn", status="in_flight", payload=payload
            )

        try:
            outcome = exchange_sse(
                req,
                consumer=assembler,
                http_timeout=self.http_timeout,
                total_timeout=total_timeout,
                watchdog_ceiling=watchdog_ceiling,
                cancel=self._invoke_cancel,
                first_event_timeout=self.options.stream_first_event_timeout_seconds,
                idle_timeout=self.options.stream_idle_timeout_seconds,
                on_event=journal,
                on_progress=on_progress,
                on_abort_hook=self._set_stream_abort,
                exchange_id=journal.exchange_id,
                strict_eof=True,
                idle_starts_at_headers=True,
                timeout_detail="stream_total_timeout",
                raw_outcome_names=True,
                http_error_limit=4096,
                redaction_sentinels=sentinels,
            )
            meta = dict(outcome.metrics)
            if assembler.stop_reason is not None:
                meta["stop_reason"] = assembler.stop_reason
            if assembler.error_details:
                meta["stream_error"] = dict(assembler.error_details)
            self._stream_events = list(assembler.events)
            self._stream_meta = meta
            self._stream_partial_usage = dict(assembler.usage)
            return outcome
        finally:
            journal.close()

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
        self._stream_events = []
        self._stream_meta = {}
        self._stream_partial_usage = {}
        if self.options.stream and self._invoke_cancel.is_set():
            return self._seal_turn(
                model=self.model,
                text="",
                structured=None,
                ok=False,
                error="invoke_cancelled",
                repeatable=False,
            )
        messages = messages_for_turn(self, prompt, messages)
        key = os.environ.get(self.api_key_env or _DEFAULT_KEY_ENV, "")
        base = self.base_url or os.environ.get("AGEVAL_ANTHROPIC_BASE_URL") or _DEFAULT_BASE
        loopback = is_http_loopback(base)
        if not key and not loopback:
            return self._seal_turn(
                model=self.model, text="", structured=None, ok=False, error="missing_credential"
            )
        from ageval.runtime.offline import is_offline_agent

        if is_offline_agent() and not loopback:
            return self._seal_turn(
                model=self.model, text="", structured=None, ok=False, error="offline_forced"
            )

        url = f"{base.rstrip('/')}/messages"
        system, chat = anthropic_messages(prompt, messages)
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": chat,
            "temperature": 0,
        }
        if self.options.omit_temperature:
            payload.pop("temperature", None)
        if system:
            payload["system"] = system
        catalog = anthropic_tools(tools)
        if catalog:
            payload["tools"] = catalog
        if self.extra:
            payload.update(copy.deepcopy(self.extra))
        if self.options.stream:
            payload["stream"] = True

        headers = {
            "Content-Type": "application/json",
            "anthropic-version": self.anthropic_version,
        }
        if key:
            headers["x-api-key"] = key
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        self._activity_step = begin_model_turn(self, prompt, messages)
        sentinels = tuple(redaction_sentinels or ())
        try:
            if self.options.stream:
                outcome = self._stream_exchange(
                    req, timeout=timeout, collect_dir=collect_dir, sentinels=sentinels
                )
                kind, found = outcome.kind, outcome.detail
            else:
                total_timeout, watchdog_ceiling = exchange_ceiling(self.watchdog, timeout)
                kind, found = exchange_json(
                    req,
                    http_timeout=self.http_timeout,
                    total_timeout=total_timeout,
                    watchdog_ceiling=watchdog_ceiling,
                    thread_name="anthropic-http",
                )
        except Exception:  # noqa: BLE001 — a transport crash still closes the model turn
            abort_model_turn(self, self._activity_step, reason="process_interrupted")
            self._activity_step = None
            raise

        if kind != "ok":
            return self._failure_result(kind, found)
        return self._success_result(
            raw=found if isinstance(found, dict) else {},
            payload=payload,
            collect_dir=collect_dir,
        )

    def _failure_result(self, kind: str, found: Any) -> AgentResult:
        if kind == "cancelled":
            return self._seal_turn(
                model=self.model,
                text="",
                structured=None,
                ok=False,
                error="invoke_cancelled",
                repeatable=False,
            )
        if kind == "watchdog":
            msg = f"TimeoutError:anthropic_http_watchdog:{self.watchdog:g}"
            return self._seal_turn(
                model=self.model,
                text="",
                structured=None,
                ok=False,
                error=msg,
                metadata={"executor_kind": _SOURCE},
                failure=TransportStall(msg, kind="watchdog"),
                usage=LOST_ON_TIMEOUT,
            )
        if kind == "protocol":
            msg = f"ProtocolError:{found}"
            return self._seal_turn(
                model=self.model,
                text="",
                structured=None,
                ok=False,
                error=msg,
                metadata={"executor_kind": _SOURCE},
                repeatable=False,
                failure=ProtocolError(msg, kind=str(found or "bad_json")),
            )
        if kind == "http":
            assert isinstance(found, dict)
            code = int(found["http_code"])
            body = found.get("http_body")
            if http_status_is_config_error(code):
                msg = f"ModelConfigError:HTTPError:{code}"
                return self._seal_turn(
                    model=self.model,
                    text="",
                    structured=None,
                    ok=False,
                    error=msg,
                    metadata={
                        "executor_kind": _SOURCE,
                        "http_error_body": body,
                        "error_kind": ModelConfigError.kind,
                    },
                    repeatable=False,
                    failure=ModelConfigError(msg),
                )
            msg = f"HTTPError:{code}"
            return self._seal_turn(
                model=self.model,
                text="",
                structured=None,
                ok=False,
                error=msg,
                metadata={"executor_kind": _SOURCE, "http_error_body": body},
                failure=TransportStall(msg, kind="http"),
                usage=LOST_ON_TIMEOUT,
            )
        msg = str(found)
        return self._seal_turn(
            model=self.model,
            text="",
            structured=None,
            ok=False,
            error=msg,
            metadata={"executor_kind": _SOURCE},
            failure=TransportStall(msg, kind="transport"),
            usage=LOST_ON_TIMEOUT,
        )

    def _success_result(
        self,
        *,
        raw: dict[str, Any],
        payload: Mapping[str, Any],
        collect_dir: str | None,
    ) -> AgentResult:
        text, thought, tool_calls = parse_anthropic_content(raw.get("content"))
        refused = raw.get("stop_reason") == "refusal"
        if not refused and not text and not tool_calls:
            text = json.dumps(raw)[:4000]
        structured = _json_object(text)
        events: list[dict[str, object]] = []
        if thought and not self.options.stream:
            events.append(
                {
                    "kind": "text",
                    "channel": "thought",
                    "text": thought[-8000:],
                    "source": _SOURCE,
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
                "source": _SOURCE,
            }
            for call in tool_calls
        )
        if collect_dir:
            write_exchange_artifacts(collect_dir, payload, raw)
        usage, extra = normalize_anthropic_usage(raw.get("usage"), response_id=raw.get("id"))
        if refused:
            return self._seal_turn(
                model=self.model,
                text=(text or "")[-8000:],
                structured=None,
                ok=False,
                error="model_refusal",
                repeatable=False,
                events=tuple(events),
                tool_calls=tool_calls,
                usage=adopt_usage(usage),
                extra=extra,
                metadata={
                    "executor_kind": _SOURCE,
                    "stop_reason": "refusal",
                    "error_origin": "model_refusal",
                },
            )
        return self._seal_turn(
            model=self.model,
            text=(text or "")[-8000:],
            structured=structured,
            ok=True,
            error=None,
            events=tuple(events),
            tool_calls=tool_calls,
            usage=adopt_usage(usage),
            extra=extra,
            metadata={"executor_kind": _SOURCE},
        )


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        structured = json.loads(text) if text else None
    except json.JSONDecodeError:
        return None
    return structured if isinstance(structured, dict) else None


__all__ = [
    "AnthropicHTTPExecutor",
    "anthropic_messages",
    "anthropic_tools",
]
