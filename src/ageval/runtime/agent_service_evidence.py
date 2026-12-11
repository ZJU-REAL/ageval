"""Evidence helpers for ParentAgentService invokes.

Trajectory is observational only — never PASS authority.
"""

from __future__ import annotations

import contextlib
from typing import Any

from ageval.evidence.redaction import RedactionError
from ageval.evidence.store import AttemptEvidenceStore, InvocationHandle
from ageval.model.usage import LOST_ON_TIMEOUT, NOT_REPORTED, to_sealed_document
from ageval.runtime.rpc_transport import ToolCallPayload


def map_error_status(error: str | None) -> str:
    """Terminal status for a failed invoke; everything unclassified is failed."""
    if error in {"TimeoutExpired", "timeout"}:
        return "timeout"
    if error in {"CancelledError", "cancelled", "KeyboardInterrupt", "invoke_cancelled"}:
        return "cancelled"
    return "failed"


def seal_failure(
    handle: Any,
    *,
    status: str,
    error: str,
    latency_ms: float,
) -> None:
    if handle is None:
        return
    reason = (
        LOST_ON_TIMEOUT
        if status == "timeout" or error in {"TimeoutExpired", "timeout"}
        else NOT_REPORTED
    )
    with contextlib.suppress(RedactionError):
        handle.seal(
            status=status,
            final_response=None,
            error=error,
            latency_ms=latency_ms,
            usage=reason.to_sealed(),
        )


def write_invoke_request(
    handle: Any,
    *,
    prompt: str,
    profile_id: str,
    kind: str,
    model: str,
    actor_id: str | None = None,
    tools: Any = None,
    messages: Any = None,
) -> None:
    """Write request.json + invoke_start lifecycle event. Raises RedactionError."""
    chat = messages if isinstance(messages, list) and messages else None
    request: dict[str, Any] = {
        "messages": chat if chat is not None else [{"role": "user", "content": prompt}],
        "profile_id": profile_id,
        "executor_kind": kind,
        "model": model,
    }
    if actor_id:
        request["actor_id"] = actor_id
    if isinstance(tools, list) and tools:
        request["tools"] = tools
    handle.write_request(request)
    handle.append_event(
        {
            "type": "lifecycle",
            "phase": "invoke_start",
            "source": "agent_service",
            **({"actor_id": actor_id} if actor_id else {}),
        }
    )


def seal_invoke_result(
    handle: Any,
    *,
    result: Any,
    latency_ms: float,
) -> str | None:
    """Stream the executor's events, then seal this invocation.

    The Attempt trajectory is written later, by the record phase, from what is
    sealed here. Returns ``"redaction_failed"`` on RedactionError, else None.
    """
    # Stream backend events into invocation events.jsonl.
    events = getattr(result, "events", ()) or ()
    for ev in events:
        if isinstance(ev, dict):
            handle.append_event(ev)
    stderr = getattr(result, "stderr", "") or ""
    if stderr:
        handle.write_stderr(stderr)
    # Source refs as events (digests only — paths are under evidence root).
    for ref in getattr(result, "source_refs", ()) or ():
        if isinstance(ref, dict):
            handle.append_event(
                {
                    "type": "source_ref",
                    "kind": ref.get("kind"),
                    "digest": ref.get("digest"),
                    "source": "executor",
                }
            )

    executor_meta = getattr(result, "metadata", None)
    executor_meta = dict(executor_meta) if isinstance(executor_meta, dict) else {}
    sealed_usage = to_sealed_document(getattr(result, "usage", None))
    try:
        if result.ok:
            handle.seal(
                status="completed",
                final_response={
                    "content": (result.text or "")[-8000:],
                    "structured_output": (
                        result.structured if isinstance(result.structured, dict) else None
                    ),
                    "usage": sealed_usage,
                    "extra": getattr(result, "extra", None),
                    "session": {
                        "reusable": False,
                        "handle": None,
                        "note": "ephemeral; no reusable session secret",
                    },
                },
                latency_ms=latency_ms,
                executor_metadata=executor_meta,
            )
        else:
            detail = executor_meta.get("error_detail")
            extra = getattr(result, "extra", None)
            handle.seal(
                status=map_error_status(result.error),
                final_response=None,
                error=result.error,
                latency_ms=latency_ms,
                error_detail=str(detail).strip() if isinstance(detail, str) and detail else None,
                executor_metadata=executor_meta,
                usage=sealed_usage,
                extra=extra if isinstance(extra, dict) else None,
            )
    except RedactionError:
        return "redaction_failed"
    return None


def begin_invoke_evidence(
    store: AttemptEvidenceStore | None,
    *,
    profile_id: str,
    executor_kind: str,
    model: str,
    surface: str,
    prompt: str,
    actor_id: str | None = None,
    tools: Any = None,
    messages: Any = None,
) -> tuple[InvocationHandle | None, str | None]:
    """Open an invocation record and write its request. Redaction failure refuses."""
    if store is None:
        return None, None
    handle = store.begin_invocation(
        profile_id=profile_id,
        executor_kind=executor_kind,
        model=model,
        surface=surface,
    )
    try:
        write_invoke_request(
            handle,
            prompt=prompt,
            profile_id=profile_id,
            kind=executor_kind,
            model=model,
            actor_id=actor_id,
            tools=tools,
            messages=messages,
        )
    except RedactionError:
        # The store already sealed this invocation as redaction_failed.
        return handle, "redaction_failed"
    return handle, None


def seal_crash_evidence(
    handle: InvocationHandle | None,
    *,
    exc: BaseException,
    kind: str,
    detail: str,
    latency_ms: float,
) -> None:
    """Append a crash lifecycle event and seal the invocation as crashed."""
    if handle is None:
        return
    event: dict[str, object] = {
        "type": "lifecycle",
        "phase": "crash",
        "error_type": type(exc).__name__,
        "kind": kind,
        "source": "agent_service",
    }
    if detail:
        event["detail"] = detail
    handle.append_event(event)
    seal_failure(handle, status="crash", error=kind, latency_ms=latency_ms)


def public_tool_calls(result: Any) -> list[ToolCallPayload]:
    """Normalize executor tool calls for the worker wire response."""
    raw = getattr(result, "tool_calls", None) or ()
    out: list[ToolCallPayload] = []
    for item in raw:
        if isinstance(item, dict) and str(item.get("name") or ""):
            args = item.get("arguments")
            out.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "arguments": dict(args) if isinstance(args, dict) else {},
                }
            )
    return out


def build_observation_event(
    *,
    tool_call_id: str,
    function_name: str | None,
    content: str,
    error: bool,
    raw_output: Any = None,
) -> dict[str, object]:
    """Build the supplement event appended for a domain-tool observation."""
    event: dict[str, object] = {
        "kind": "tool",
        "phase": "update",
        "tool_call_id": tool_call_id,
        "function_name": str(function_name or ""),
        "content": content,
        "status": "failed" if error else "completed",
        "source": "ageval",
    }
    if raw_output is not None:
        event["raw_output"] = raw_output
    return event
