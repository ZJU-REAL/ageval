"""Activity-log replay, alignment verification, and settlement for ParentAgentService.

Encapsulates all reads and writes against ``activity.jsonl`` for sessions,
invokes, resume reconciliation, and domain-tool observations so the invoke
coordinator stays concise and activity logic is independently testable.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.activity_schema import canonical_digest
from ageval.evidence.activity_scope import ActivityScope, reconcile_inflight_tail
from ageval.evidence.redaction import RedactionError, redact_and_assert
from ageval.evidence.store import AttemptEvidenceStore, InvocationHandle
from ageval.model.errors import FATAL_INVOKE_PAYLOAD_KEY, is_fatal_invoke_payload
from ageval.model.usage import to_sealed_document
from ageval.runtime.quota_gate import InvokeTicket
from ageval.runtime.rpc_transport import RpcPayload
from ageval.runtime.session_store import SessionBinding


def activity_usage(raw: Any) -> dict[str, object] | None:
    """Sealed usage for an invoke record. Absent usage stays absent."""
    if raw is None:
        return None
    sealed = to_sealed_document(raw)
    return dict(sealed) if sealed is not None else None


@dataclass(slots=True)
class InvokeActivityBridge:
    """Stateless adapter bridging ``ParentAgentService`` invokes with ``ActivityLog``."""

    activity: ActivityLog | None = None
    evidence_store: AttemptEvidenceStore | None = None
    environment_reattached: bool = False
    checkpoint_capture: Callable[[int], Any] | None = None
    elapsed_ms_provider: Callable[[], float | int | None] | None = None
    read_partial: Callable[[], str | None] | None = None

    def log_session(self, binding: SessionBinding, environment: str | None) -> None:
        if self.activity is None:
            return
        if self.activity.session_record(binding.session_id) is not None:
            return
        self.activity.append(
            request_id=binding.session_id,
            kind="session",
            status="completed",
            payload={
                "session_id": binding.session_id,
                "profile_id": binding.profile_id,
                "actor_id": binding.actor_id,
                "environment": environment,
                "executor_kind": binding.executor_kind,
                "native_session_id": None,
            },
        )

    def replay_completed_invoke(
        self,
        *,
        session_id: str,
        prompt: str,
        tools: Any,
        messages: Any,
        request_id: str | None,
        remaining_after: int,
        on_reopen_handle: Callable[[str, InvocationHandle], None],
    ) -> tuple[RpcPayload | None, str | None]:
        """Return ``(replayed_response, fatal_error)`` when ``request_id`` already completed."""
        if self.activity is None or not isinstance(request_id, str) or not request_id.strip():
            return None, None
        rid = request_id.strip()
        if self.activity.latest_status(kind="invoke", request_id=rid) != "completed":
            return None, None
        if not self.invoke_inputs_match(rid, prompt, tools, messages):
            return (
                {"ok": False, "error": "session_alignment_mismatch"},
                "session_alignment_mismatch",
            )
        completed = self.activity.records_for(kind="invoke", request_id=rid)[-1]
        payload = completed.payload
        if payload.get("session_id") != session_id:
            return None, None
        if is_fatal_invoke_payload(payload):
            return None, None
        inv = payload.get("invocation_id")
        if isinstance(inv, str):
            self.reopen_logged_invocation_id(session_id, inv, on_reopen_handle=on_reopen_handle)
        inherited = payload.get("inherited") is True
        raw_text = payload.get("text")
        text = raw_text if isinstance(raw_text, str) else ""
        structured = payload.get("structured")
        calls = payload.get("tool_calls")
        raw_usage = payload.get("usage")
        error = payload.get("error")
        return (
            {
                "ok": bool(payload.get("ok")),
                "error": error if isinstance(error, str) else None,
                "model": str(payload.get("model") or ""),
                "usage": None if inherited else raw_usage if isinstance(raw_usage, dict) else None,
                "text": text[-4000:],
                "structured": structured if isinstance(structured, dict) else None,
                "provider_session_handle": None,
                "remaining_after": remaining_after,
                "invocation_id": inv if isinstance(inv, str) else None,
                "evidence_relative": None,
                "tool_calls": calls if isinstance(calls, list) else [],
            },
            None,
        )

    def invoke_inputs_match(self, request_id: str, prompt: str, tools: Any, messages: Any) -> bool:
        assert self.activity is not None
        inflight = None
        for record in self.activity.records_for(kind="invoke", request_id=request_id):
            if record.status == "in_flight":
                inflight = record
        if inflight is None:
            return True
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()
        stored_prompt = inflight.payload.get("prompt")
        try:
            cleaned_prompt = redact_and_assert(prompt, extra_sentinels=sentinels)
        except RedactionError:
            return False
        return (
            stored_prompt == cleaned_prompt
            and inflight.payload.get("tools_digest") == self.value_digest(tools)
            and inflight.payload.get("messages_digest") == self.value_digest(messages)
        )

    def value_digest(self, value: Any) -> str:
        if value is None:
            return canonical_digest(None)
        sentinels = tuple(self.evidence_store.sentinels) if self.evidence_store else ()
        try:
            cleaned = redact_and_assert(value, extra_sentinels=sentinels)
        except RedactionError:
            cleaned = None
        return canonical_digest(cleaned)

    def invoke_is_inflight(self, request_id: str) -> bool:
        if self.activity is None:
            return False
        return self.activity.latest_status(kind="invoke", request_id=request_id) == "in_flight"

    def invoke_is_replayable(self, request_id: str) -> bool:
        if self.activity is None:
            return False
        records = self.activity.records_for(kind="invoke", request_id=request_id)
        if not records or records[-1].status != "completed":
            return False
        return not is_fatal_invoke_payload(records[-1].payload)

    @staticmethod
    def turn_of(binding: SessionBinding, ticket: InvokeTicket) -> int:
        if isinstance(ticket.turn_index, int) and not isinstance(ticket.turn_index, bool):
            return ticket.turn_index
        prefix = f"req_{binding.session_id}_turn_"
        if ticket.request_id.startswith(prefix) and ticket.request_id[len(prefix) :].isdigit():
            return int(ticket.request_id[len(prefix) :])
        return 1

    def log_invoke_inflight(
        self,
        binding: SessionBinding,
        ticket: InvokeTicket,
        handle: InvocationHandle | None,
    ) -> None:
        if self.activity is None:
            return
        self.activity.append(
            request_id=ticket.request_id,
            kind="invoke",
            status="in_flight",
            payload={
                "session_id": binding.session_id,
                "turn_index": self.turn_of(binding, ticket),
                "prompt": ticket.prompt,
                "tools_digest": self.value_digest(ticket.tools),
                "messages_digest": self.value_digest(ticket.messages),
                "explicit_messages": ticket.messages,
                "invocation_id": None if handle is None else handle.invocation_id,
            },
        )

    def bind_activity_scope(self, binding: SessionBinding, request_id: str) -> ActivityScope | None:
        if self.activity is None:
            return None
        scope = ActivityScope(
            self.activity,
            session_id=binding.session_id,
            invoke_request_id=request_id,
            environment_reattached=self.environment_reattached,
        )
        scope.elapsed_ms_provider = self.elapsed_ms_provider
        bind = getattr(binding.executor, "bind_activity", None)
        if callable(bind):
            bind(scope)
        else:
            binding.executor.activity = scope
        scope.capture = self.checkpoint_capture
        return scope

    def reconcile_resume(self, scope: ActivityScope) -> None:
        raw_partial = self.read_partial() if callable(self.read_partial) else None
        partial = raw_partial if isinstance(raw_partial, str) else None
        reconcile_inflight_tail(scope, partial_output=partial, prepare=self._checkpoint_prepare())

    def settle_invoke(
        self,
        binding: SessionBinding,
        ticket: InvokeTicket,
        handle: InvocationHandle | None,
        response: RpcPayload,
        *,
        fatal_invoke: tuple[str, str] | None = None,
    ) -> RpcPayload:
        if self.activity is None:
            return response
        if self.activity.latest_status(kind="invoke", request_id=ticket.request_id) != "in_flight":
            return response
        elapsed = self.elapsed_ms_provider() if callable(self.elapsed_ms_provider) else None
        raw_text = response.get("text")
        text = raw_text if isinstance(raw_text, str) else ""
        structured = response.get("structured")
        calls = response.get("tool_calls")
        raw_error = response.get("error")
        payload: dict[str, object] = {
            "session_id": binding.session_id,
            "turn_index": self.turn_of(binding, ticket),
            "ok": bool(response.get("ok")),
            "text": text,
            "structured": structured if isinstance(structured, dict) else None,
            "tool_calls": calls if isinstance(calls, list) else [],
            "usage": activity_usage(response.get("usage")),
            "error": raw_error if isinstance(raw_error, str) else None,
            "checkpoint_seq": None,
            "invocation_id": handle.invocation_id
            if handle is not None
            else response.get("invocation_id"),
        }
        if fatal_invoke is not None:
            payload[FATAL_INVOKE_PAYLOAD_KEY] = fatal_invoke[0]
        if isinstance(elapsed, int | float) and not isinstance(elapsed, bool):
            payload["elapsed_ms"] = float(elapsed)
        self.activity.append(
            request_id=ticket.request_id,
            kind="invoke",
            status="completed",
            payload=payload,
            prepare=self._checkpoint_prepare(),
        )
        return response

    def reopen_logged_invocation(
        self,
        binding: SessionBinding,
        request_id: str,
        *,
        on_reopen_handle: Callable[[str, InvocationHandle], None],
    ) -> InvocationHandle | None:
        if self.activity is None:
            return None
        inv: str | None = None
        for record in self.activity.records_for(kind="invoke", request_id=request_id):
            raw = record.payload.get("invocation_id")
            if isinstance(raw, str) and raw:
                inv = raw
        if inv is None:
            return None
        return self.reopen_logged_invocation_id(
            binding.session_id, inv, on_reopen_handle=on_reopen_handle
        )

    def reopen_logged_invocation_id(
        self,
        session_id: str,
        invocation_id: str,
        *,
        on_reopen_handle: Callable[[str, InvocationHandle], None],
    ) -> InvocationHandle | None:
        if self.evidence_store is None:
            return None
        handle = self.evidence_store.reopen_invocation(invocation_id)
        if handle is None:
            return None
        on_reopen_handle(session_id, handle)
        return handle

    def replay_observation(self, session_id: str, tool_call_id: str) -> RpcPayload | None:
        if self.activity is None:
            return None
        request_id = f"obs_{session_id}_{tool_call_id}"
        if self.activity.latest_status(kind="tool_call", request_id=request_id) != "completed":
            return None
        return {"ok": True, "tool_call_id": tool_call_id, "replayed": True}

    def log_observation(
        self,
        session_id: str,
        tool_call_id: str,
        *,
        content: str,
        function_name: str,
        error: bool,
        raw_output: Any,
        last_invocation_id: str | None,
    ) -> None:
        if self.activity is None:
            return
        request_id = f"obs_{session_id}_{tool_call_id}"
        if self.activity.latest_status(kind="tool_call", request_id=request_id) == "completed":
            return
        invoke_request_id = (
            self._invoke_request_for_invocation(last_invocation_id)
            if last_invocation_id is not None
            else ""
        )
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="in_flight",
            payload={
                "session_id": session_id,
                "invoke_request_id": invoke_request_id,
                "tool_call_id": tool_call_id,
                "tool_name": function_name or "domain",
                "tool_kind": "domain",
                "arguments": {},
                "replay_safe": False,
                "system_effect": False,
                "timeout_sec": None,
                "deadline_utc": None,
            },
        )
        completed_payload: dict[str, object] = {
            "session_id": session_id,
            "invoke_request_id": invoke_request_id,
            "tool_call_id": tool_call_id,
            "outcome": "error" if error else "ok",
            "exit_code": None,
            "content": content,
            "stderr": None,
            "raw_output": raw_output,
            "checkpoint_seq": None,
        }
        provider = self.elapsed_ms_provider
        if callable(provider):
            elapsed = provider()
            if not isinstance(elapsed, bool) and isinstance(elapsed, int | float):
                completed_payload["elapsed_ms"] = float(elapsed)
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="completed",
            payload=completed_payload,
            prepare=self._checkpoint_prepare(),
        )

    def log_mcp_tool_inflight(
        self,
        *,
        request_id: str,
        session_id: str,
        invoke_request_id: str,
        tool_call_id: str,
        server: str,
        server_version: str | None,
        tool_name: str,
        arguments: dict[str, object],
        call_index: int,
        timeout_sec: float | None = None,
    ) -> None:
        """Append redacted pre-effect ``in_flight`` MCP ``tool_call`` record."""
        if self.activity is None:
            return
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="in_flight",
            payload={
                "session_id": session_id,
                "invoke_request_id": invoke_request_id,
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "tool_kind": "mcp",
                "server": server,
                "server_version": server_version,
                "arguments": dict(arguments),
                "replay_safe": False,
                "system_effect": False,
                "timeout_sec": timeout_sec,
                "deadline_utc": None,
                "call_index": call_index,
            },
        )

    def log_mcp_tool_completed(
        self,
        *,
        request_id: str,
        session_id: str,
        invoke_request_id: str,
        tool_call_id: str,
        server: str,
        server_version: str | None,
        tool_name: str,
        is_error: bool,
        content: str,
        raw_output: object,
        call_index: int,
        structured_content: object = None,
        elapsed_ms: float | None = None,
    ) -> None:
        """Append redacted post-effect ``completed`` MCP ``tool_call`` record."""
        if self.activity is None:
            return
        payload: dict[str, object] = {
            "session_id": session_id,
            "invoke_request_id": invoke_request_id,
            "tool_call_id": tool_call_id,
            "tool_kind": "mcp",
            "server": server,
            "server_version": server_version,
            "tool_name": tool_name,
            "outcome": "error" if is_error else "ok",
            "is_error": bool(is_error),
            "exit_code": None,
            "content": content,
            "stderr": None,
            "raw_output": raw_output,
            "checkpoint_seq": None,
            "call_index": call_index,
        }
        if structured_content is not None:
            payload["structured_content"] = structured_content
        if elapsed_ms is not None:
            payload["elapsed_ms"] = float(elapsed_ms)
        else:
            provider = self.elapsed_ms_provider
            if callable(provider):
                elapsed = provider()
                if not isinstance(elapsed, bool) and isinstance(elapsed, int | float):
                    payload["elapsed_ms"] = float(elapsed)
        self.activity.append(
            request_id=request_id,
            kind="tool_call",
            status="completed",
            payload=payload,
            prepare=self._checkpoint_prepare(),
        )

    def _checkpoint_prepare(self) -> Callable[[int], dict[str, object]]:
        capture = self.checkpoint_capture

        def prepare(seq: int) -> dict[str, object]:
            if not callable(capture):
                return {}
            return {"checkpoint_seq": capture(seq)}

        return prepare

    def _invoke_request_for_invocation(self, invocation_id: str) -> str:
        if self.activity is None:
            return ""
        for record in reversed(self.activity.records):
            if record.kind != "invoke":
                continue
            if record.payload.get("invocation_id") == invocation_id:
                return record.request_id
        return ""
