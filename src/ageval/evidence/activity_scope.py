"""Per-invoke ``ActivityScope`` facade and in-flight tail reconciliation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.activity_projection import project_messages
from ageval.evidence.activity_schema import ActivityPayload, ActivityRecord, raise_invalid


class ActivityScope:
    """Per-invoke view an executor uses to log steps and project context."""

    def __init__(
        self,
        log: ActivityLog,
        *,
        session_id: str,
        invoke_request_id: str,
        environment_reattached: bool = False,
    ) -> None:
        self.log = log
        self.session_id = session_id
        self.invoke_request_id = invoke_request_id
        self.environment_reattached = environment_reattached
        # Parent phase clock (``AttemptCtx.active_elapsed_ms``). Stall time is
        # already excluded. Unset scopes omit ``elapsed_ms`` so older lines stay valid.
        self.elapsed_ms_provider: Callable[[], Any] | None = None
        self.capture: Callable[[int], Any] | None = None

    def record_model_turn_in_flight(
        self,
        step_index: int,
        delta_messages: list[ActivityPayload],
        *,
        system_section_deltas: Mapping[str, Any] | None = None,
    ) -> ActivityRecord:
        return self.log.append(
            request_id=f"mt_{self.invoke_request_id}_{step_index}",
            kind="model_turn",
            status="in_flight",
            payload={
                "session_id": self.session_id,
                "invoke_request_id": self.invoke_request_id,
                "step_index": step_index,
                "delta_messages": delta_messages,
                "system_section_deltas": system_section_deltas,
            },
        )

    def record_model_turn_delta(
        self,
        step_index: int,
        *,
        channel: str,
        text: str,
        tool_index: int | None = None,
        tool_call_id: str | None = None,
    ) -> ActivityRecord:
        """Append one live fragment. The terminal line still seals the turn once."""
        payload = self._with_elapsed(
            {
                "session_id": self.session_id,
                "invoke_request_id": self.invoke_request_id,
                "step_index": step_index,
                "channel": channel,
                "text": text,
            }
        )
        if tool_index is not None:
            payload["tool_index"] = tool_index
        if tool_call_id is not None:
            payload["tool_call_id"] = tool_call_id
        return self.log.append(
            request_id=f"mt_{self.invoke_request_id}_{step_index}",
            kind="model_turn",
            status="delta",
            payload=payload,
        )

    def record_model_turn_completed(
        self,
        step_index: int,
        *,
        assistant_text: str,
        thought: str | None = None,
        tool_calls: list[ActivityPayload] | None = None,
        usage: Mapping[str, Any] | None = None,
        stop_reason: str | None = None,
    ) -> ActivityRecord:
        return self.log.append(
            request_id=f"mt_{self.invoke_request_id}_{step_index}",
            kind="model_turn",
            status="completed",
            payload=self._with_elapsed(
                {
                    "session_id": self.session_id,
                    "invoke_request_id": self.invoke_request_id,
                    "step_index": step_index,
                    "assistant_text": assistant_text,
                    "thought": thought,
                    "tool_calls": list(tool_calls or []),
                    "usage": dict(usage) if usage is not None else None,
                    "stop_reason": stop_reason,
                }
            ),
        )

    def record_model_turn_aborted(
        self,
        step_index: int,
        *,
        partial_text: str = "",
        partial_thought: str | None = None,
        reason: str,
    ) -> ActivityRecord:
        return self.log.append(
            request_id=f"mt_{self.invoke_request_id}_{step_index}",
            kind="model_turn",
            status="aborted",
            payload=self._with_elapsed(
                {
                    "session_id": self.session_id,
                    "invoke_request_id": self.invoke_request_id,
                    "step_index": step_index,
                    "partial_text": partial_text,
                    "partial_thought": partial_thought,
                    "reason": reason,
                }
            ),
        )

    def record_tool_call_in_flight(
        self,
        tool_call_id: str,
        tool_name: str,
        tool_kind: str,
        arguments: Mapping[str, Any],
        *,
        replay_safe: bool = False,
        system_effect: bool = False,
        timeout_sec: float | None = None,
        deadline_utc: str | None = None,
        request_id: str | None = None,
    ) -> ActivityRecord:
        return self.log.append(
            request_id=request_id or f"tool_{self.session_id}_{tool_call_id}",
            kind="tool_call",
            status="in_flight",
            payload={
                "session_id": self.session_id,
                "invoke_request_id": self.invoke_request_id,
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "tool_kind": tool_kind,
                "arguments": dict(arguments),
                "replay_safe": replay_safe,
                "system_effect": system_effect,
                "timeout_sec": timeout_sec,
                "deadline_utc": deadline_utc,
            },
        )

    def record_tool_call_completed(
        self,
        tool_call_id: str,
        *,
        outcome: str,
        exit_code: int | None,
        content: str,
        stderr: str | None = None,
        raw_output: Any = None,
        checkpoint_seq: int | None = None,
        request_id: str | None = None,
        prepare: Callable[[int], Mapping[str, Any]] | None = None,
    ) -> ActivityRecord:
        payload: ActivityPayload = self._with_elapsed(
            {
                "session_id": self.session_id,
                "invoke_request_id": self.invoke_request_id,
                "tool_call_id": tool_call_id,
                "outcome": outcome,
                "exit_code": exit_code,
                "content": content,
                "stderr": stderr,
                "raw_output": raw_output,
                "checkpoint_seq": checkpoint_seq,
            }
        )
        return self.log.append(
            request_id=request_id or f"tool_{self.session_id}_{tool_call_id}",
            kind="tool_call",
            status="completed",
            payload=payload,
            prepare=prepare,
        )

    def record_compaction(
        self,
        *,
        source: str,
        replaces_through_seq: int | None = None,
        summary_messages: list[ActivityPayload] | None = None,
        native_journal_rel: str | None = None,
        usage: Mapping[str, Any] | None = None,
        checkpoint_seq: int | None = None,
        prepare: Callable[[int], Mapping[str, Any]] | None = None,
    ) -> ActivityRecord:
        request_id = f"cmp_{self.session_id}_{self.invoke_request_id}"
        self.log.append(
            request_id=request_id,
            kind="compaction",
            status="in_flight",
            payload={
                "session_id": self.session_id,
                "invoke_request_id": self.invoke_request_id,
                "source": source,
            },
        )
        return self.log.append(
            request_id=request_id,
            kind="compaction",
            status="completed",
            payload=self._with_elapsed(
                {
                    "session_id": self.session_id,
                    "invoke_request_id": self.invoke_request_id,
                    "source": source,
                    "replaces_through_seq": replaces_through_seq,
                    "summary_messages": summary_messages,
                    "native_journal_rel": native_journal_rel,
                    "usage": dict(usage) if usage is not None else None,
                    "checkpoint_seq": checkpoint_seq,
                }
            ),
            prepare=prepare,
        )

    def _with_elapsed(self, payload: ActivityPayload) -> ActivityPayload:
        """Stamp cumulative active phase time. Omitted when no parent clock is bound."""
        provider = self.elapsed_ms_provider
        if not callable(provider):
            return payload
        elapsed = provider()
        if isinstance(elapsed, bool) or not isinstance(elapsed, int | float):
            return payload
        stamped = dict(payload)
        stamped["elapsed_ms"] = float(elapsed)
        return stamped

    def completed_steps(self) -> list[ActivityRecord]:
        return [
            record
            for record in self.log.records
            if record.status == "completed"
            and record.payload.get("session_id") == self.session_id
            and (
                record.kind == "invoke"
                and record.request_id == self.invoke_request_id
                or record.payload.get("invoke_request_id") == self.invoke_request_id
            )
        ]

    def inflight_step(self) -> ActivityRecord | None:
        return self.log.open_inflight(
            kinds=frozenset({"model_turn", "tool_call"}),
            session_id=self.session_id,
            invoke_request_id=self.invoke_request_id,
        )

    def mark_aborted(self, request_id: str, *, reason: str) -> ActivityRecord:
        inflight = None
        for record in self.log.records:
            if record.request_id == request_id and record.status == "in_flight":
                inflight = record
        if inflight is None:
            raise_invalid(f"no in-flight activity record {request_id}")
        if inflight.kind == "model_turn":
            partial_text = str(inflight.payload.get("partial_text") or "")
            partial_thought = inflight.payload.get("partial_thought")
            thought = partial_thought if isinstance(partial_thought, str) else ""
            for record in self.log.records:
                if record.request_id != request_id or record.status != "delta":
                    continue
                text = record.payload.get("text")
                if not isinstance(text, str):
                    continue
                if record.payload.get("channel") == "assistant":
                    partial_text += text
                elif record.payload.get("channel") == "thought":
                    thought += text
            return self.record_model_turn_aborted(
                int(inflight.payload.get("step_index") or 0),
                partial_text=partial_text,
                partial_thought=thought or None,
                reason=reason,
            )
        if inflight.kind == "tool_call":
            return self.log.append(
                request_id=request_id,
                kind="tool_call",
                status="aborted",
                payload={
                    "session_id": self.session_id,
                    "invoke_request_id": self.invoke_request_id,
                    "tool_call_id": str(inflight.payload.get("tool_call_id") or ""),
                    "reason": reason,
                },
            )
        raise_invalid(f"cannot abort activity kind {inflight.kind}")

    def project_messages(self) -> list[ActivityPayload]:
        return project_messages(self.log.records, self.session_id)


def reconcile_inflight_tail(
    scope: ActivityScope,
    *,
    partial_output: str | None = None,
    prepare: Callable[[int], Mapping[str, Any]] | None = None,
) -> None:
    """Close a cut-off step before the executor continues.

    A cut-off model turn is aborted and sent again. A replay-safe tool is
    aborted so the executor may re-run it. Any other cut-off tool completes
    as ``interrupted`` and is not executed again.
    """
    inflight = scope.inflight_step()
    if inflight is None:
        return
    if inflight.kind == "model_turn":
        scope.mark_aborted(inflight.request_id, reason="process_interrupted")
        return
    if inflight.kind != "tool_call":
        return
    if inflight.payload.get("replay_safe") is True:
        scope.mark_aborted(inflight.request_id, reason="rerun_replay_safe")
        return
    content = partial_output or "[tool execution interrupted by process restart]"
    scope.record_tool_call_completed(
        str(inflight.payload.get("tool_call_id") or ""),
        outcome="interrupted",
        exit_code=None,
        content=content,
        request_id=inflight.request_id,
        prepare=prepare,
    )


__all__ = ["ActivityScope", "reconcile_inflight_tail"]
