"""Map NVIDIA nooa event_manager dumps to ``ageval.trajectory.event/1``.

Vendor-native rows stay in ``backend_raw/``. This module never emits ACP
``session_update`` shapes. Imports only the pure-stdlib
``ageval.evidence.trajectory_events`` builder so it runs identically on host
and inside uploaded container boxes.

``items()`` only returns events the backend *recorded* for the LLM. Runtime
events (``LLMComplete``, ``BeforeTurn``, …) use ``Role.RUNTIME_EVENT`` and
are notify-only — they must be tapped via ``on("*")`` during invoke.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from ageval.evidence.trajectory_events import (
    DEFAULT_TEXT_CLIP,
    EVENT_SCHEMA_VERSION,
    EventTiming,
    TrajectoryEvent,
    TrajectoryEventBuilder,
    coerce_elapsed_ms,
    coerce_event_at,
    extract_timing,
    infer_tool_kind,
    iso_delta_ms,
    parse_tool_args,
    stringify_value,
    utc_now_iso,
)

_TAP_ERRORS = (TypeError, ValueError, AttributeError, KeyError, RuntimeError)

SCHEMA = EVENT_SCHEMA_VERSION
_SOURCE = "nooa"
_SKIP_KINDS = frozenset(
    {
        "BeforeTurn",
        "AfterTurn",
        "BeforeAgentCall",
        "AfterAgentCall",
        "LLMCallStart",
        "LLMCallEnd",
        "TuiSessionResumed",
        "TuiSessionCleared",
        "DebugTrace",
        "SystemPrompt",
        "Notification",
        "Summary",
    }
)


class EventTap:
    """Live collector across child managers, runtime events, and middleware."""

    _orig_add: Any = None
    _active: list[EventTap] = []

    def __init__(self) -> None:
        self._rows: list[dict[str, object]] = []
        self._seen: set[str] = set()
        self._unsubs: list[Callable[[], None]] = []
        self.stats: dict[str, object] = {"attached": False, "add_calls": 0}

    def attach(self, agent: Any) -> EventTap:
        em = _event_manager(agent)
        if em is not None:
            on = getattr(em, "on", None)
            if callable(on):
                with suppress(_TAP_ERRORS):
                    self._unsubs.append(on("*", self._on_event))
            intercept = getattr(em, "intercept", None)
            if callable(intercept):
                with suppress(_TAP_ERRORS):
                    self._unsubs.append(intercept("llm_call", self._on_llm))
                with suppress(_TAP_ERRORS):
                    self._unsubs.append(intercept("execute_python", self._on_python))
            self.stats["attached"] = True
        self._install_add_patch()
        return self

    def _install_add_patch(self) -> None:
        try:
            from nooa.runtime.event_manager import EventManager
        except ImportError:
            return
        if EventTap._orig_add is None:
            EventTap._orig_add = EventManager.add

            def _patched(em: Any, event: Any, *args: Any, **kwargs: Any) -> Any:
                for tap in list(EventTap._active):
                    prev = tap.stats.get("add_calls")
                    tap.stats["add_calls"] = (prev if isinstance(prev, int) else 0) + 1
                    tap._on_event(event)
                return EventTap._orig_add(em, event, *args, **kwargs)

            EventManager.add = _patched  # type: ignore[method-assign]
        if self not in EventTap._active:
            EventTap._active.append(self)

    def _on_event(self, ev: Any) -> None:
        with suppress(_TAP_ERRORS):
            self._ingest(ev, tag=getattr(ev, "tag", None))

    async def _on_llm(self, ctx: Any, nxt: Any) -> Any:
        out = await nxt(ctx)
        with suppress(_TAP_ERRORS):
            self._capture_llm(out)
        return out

    async def _on_python(self, ctx: Any, nxt: Any) -> Any:
        started_at = utc_now_iso()
        t0 = time.monotonic()
        out = await nxt(ctx)
        elapsed_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        with suppress(_TAP_ERRORS):
            self._capture_python(out, started_at=started_at, elapsed_ms=elapsed_ms)
        return out

    def _capture_llm(self, ctx: Any) -> None:
        resp = getattr(ctx, "response", None)
        if resp is None:
            return
        content = getattr(resp, "content", None)
        if content is None:
            content = getattr(resp, "text", None)
        if isinstance(content, str) and content:
            self._ingest(
                {
                    "event_type": "LLMOutput",
                    "id": f"tap_llm_{len(self._rows)}",
                    "content": content,
                }
            )
        tool_calls = getattr(resp, "tool_calls", None) or []
        reasoning = getattr(resp, "reasoning_content", None) or ""
        calls: list[dict[str, object]] = []
        for call in tool_calls:
            if isinstance(call, Mapping):
                calls.append({str(k): v for k, v in call.items()})
                continue
            calls.append(
                {
                    "tool_call_id": str(
                        getattr(call, "tool_call_id", None) or getattr(call, "id", "") or ""
                    ),
                    "function_name": str(
                        getattr(call, "function_name", None) or getattr(call, "name", "") or "tool"
                    ),
                    "arguments": parse_tool_args(getattr(call, "arguments", None)),
                }
            )
        if reasoning or calls:
            self._ingest(
                {
                    "event_type": "LLMComplete",
                    "id": f"tap_llmcomplete_{len(self._rows)}",
                    "reasoning_content": reasoning if isinstance(reasoning, str) else "",
                    "tool_calls": calls,
                }
            )

    def _capture_python(
        self,
        ctx: Any,
        *,
        started_at: str | None = None,
        elapsed_ms: float | None = None,
    ) -> None:
        code = getattr(ctx, "code", None)
        result = getattr(ctx, "result", None)
        call_id = f"tap_py_{len(self._rows) + 1}"
        args: dict[str, object] = {"code": code} if isinstance(code, str) and code else {}
        start_row: dict[str, object] = {
            "event_type": "ToolCallEvent",
            "id": call_id,
            "tool_call_id": call_id,
            "name": "execute_python",
            "arguments": args,
        }
        if started_at:
            start_row["started_at"] = started_at
            start_row["at"] = started_at
        self._ingest(start_row)
        stdout = getattr(result, "stdout", "") if result is not None else ""
        stderr = getattr(result, "stderr", "") if result is not None else ""
        error = getattr(result, "error", None) if result is not None else None
        value = getattr(result, "returned_value", None) if result is not None else None
        success = bool(getattr(result, "success", True)) if result is not None else True
        end_row: dict[str, object] = {
            "event_type": "PythonOutput",
            "id": f"{call_id}_out",
            "tool_call_id": call_id,
            "execution_status": "complete" if success else "error",
            "stdout": stdout or "",
            "stderr": stderr or "",
            "error": "" if error is None else str(error),
            "value": None if value is None else _jsonable(value),
        }
        if started_at:
            end_row["started_at"] = started_at
        valid_elapsed = coerce_elapsed_ms(elapsed_ms)
        if valid_elapsed is not None:
            end_row["elapsed_ms"] = valid_elapsed
        self._ingest(end_row)

    def _ingest(self, ev: Any, *, tag: Any = None) -> None:
        row = _event_to_dict(ev)
        if row is None:
            return
        if tag is not None and "tag" not in row:
            row["tag"] = str(tag)
        vendor_ts = row.get("timestamp") or row.get("created_at")
        if isinstance(vendor_ts, str) and vendor_ts.strip():
            row.setdefault("at", vendor_ts.strip())
        elif "at" not in row:
            row["at"] = utc_now_iso()
        key = _row_key(row)
        if key in self._seen:
            # Later ToolCallEvent updates carry the result — replace, keep start.
            for i, existing in enumerate(self._rows):
                if _row_key(existing) == key:
                    first = (
                        existing.get("started_at")
                        or existing.get("timestamp")
                        or existing.get("at")
                    )
                    if isinstance(first, str) and first.strip():
                        row.setdefault("started_at", first.strip())
                    self._rows[i] = row
                    _emit_nooa_step(row)
                    return
            return
        self._seen.add(key)
        self._rows.append(row)
        _emit_nooa_step(row)

    def finish(self, agent: Any | None = None) -> list[dict[str, object]]:
        if agent is not None:
            for tag, ev in _iter_recorded(agent):
                self._ingest(ev, tag=tag)
            em = _event_manager(agent)
            if em is not None:
                self.stats["em_items"] = _safe_len(getattr(em, "items", None))
                backend = getattr(em, "_backend", None)
                self.stats["backend_len"] = _safe_len(getattr(backend, "__len__", None), backend)
        for unsub in self._unsubs:
            with suppress(_TAP_ERRORS):
                unsub()
        self._unsubs.clear()
        if self in EventTap._active:
            EventTap._active.remove(self)
        if not EventTap._active and EventTap._orig_add is not None:
            with suppress(_TAP_ERRORS):
                from nooa.runtime.event_manager import EventManager

                EventManager.add = EventTap._orig_add  # type: ignore[method-assign]
            EventTap._orig_add = None
        self.stats["native_count"] = len(self._rows)
        return list(self._rows)


def _step_log() -> Path:
    root = os.environ.get("AGEVAL_STATE_DIR") or "/tmp/.ageval-state"
    return Path(root) / "steps.jsonl"


def _emit_nooa_step(row: Mapping[str, object]) -> None:
    kind = str(row.get("event_type") or "")
    if kind == "ToolCallEvent":
        raw_args = row.get("arguments")
        step: dict[str, object] = {
            "type": "tool_call",
            "tool_call_id": str(row.get("tool_call_id") or row.get("id") or ""),
            "name": str(row.get("name") or "tool"),
            "tool_kind": "other",
            "arguments": dict(raw_args) if isinstance(raw_args, Mapping) else {},
        }
    elif kind == "PythonOutput":
        step = {
            "type": "tool_result",
            "tool_call_id": str(row.get("tool_call_id") or ""),
            "name": "execute_python",
            "outcome": "ok" if row.get("execution_status") == "complete" else "error",
            "content": str(row.get("stdout") or ""),
        }
    elif kind in {"Message", "TextOnlyReply"}:
        text = row.get("content")
        if not isinstance(text, str) or not text.strip():
            return
        step = {"type": "assistant", "content": text}
    else:
        return
    path = _step_log()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(step, ensure_ascii=False, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        return


def attach_event_tap(agent: Any) -> EventTap:
    """Subscribe before invoke so notify-only runtime events are kept."""
    return EventTap().attach(agent)


def dump_native_events(agent: Any) -> list[dict[str, object]]:
    """Snapshot recorded events (active + archived). Prefer ``EventTap``."""
    tap = EventTap()
    for tag, ev in _iter_recorded(agent):
        tap._ingest(ev, tag=tag)
    return list(tap._rows)


def to_ageval_trajectory_events(
    raw_events: Sequence[Mapping[str, object]],
    *,
    session_id: str = "nooa",
) -> list[TrajectoryEvent]:
    """Native nooa dump → Core-owned trajectory events."""
    builder = TrajectoryEventBuilder(source=_SOURCE, session_id=session_id, track_spans=True)
    emitted_tools: set[str] = set()
    pending_code: str | None = None
    llm_started_at: str | None = None
    pending_llm_elapsed: float | None = None
    last_llm_elapsed: float | None = None
    last_return: Mapping[str, object] | None = None
    has_vendor_tools = any(
        isinstance(row, Mapping)
        and _event_type(row) in {"ToolCallEvent", "ToolCall", "PythonOutput"}
        and not str(row.get("id") or "").startswith("tap_")
        for row in raw_events
    )

    def _consume_llm_timing() -> EventTiming | None:
        nonlocal pending_llm_elapsed
        if pending_llm_elapsed is None or pending_llm_elapsed <= 0:
            return None
        timing = EventTiming(elapsed_ms=float(pending_llm_elapsed))
        pending_llm_elapsed = None
        return timing

    for raw in raw_events:
        if not isinstance(raw, Mapping):
            continue
        if has_vendor_tools and str(raw.get("id") or "").startswith("tap_"):
            continue
        et = _event_type(raw)
        if et == "LLMCallStart":
            llm_started_at = coerce_event_at(raw)
            continue
        if et == "LLMCallEnd":
            end_at = coerce_event_at(raw)
            if llm_started_at and end_at:
                pending_llm_elapsed = iso_delta_ms(llm_started_at, end_at)
                if pending_llm_elapsed and pending_llm_elapsed > 0:
                    last_llm_elapsed = pending_llm_elapsed
            llm_started_at = None
            continue
        if et in _SKIP_KINDS:
            continue
        if et == "Task":
            text = str(raw.get("prompt") or "")
            if text:
                builder.thought(text)
        elif et in {"Message", "TextOnlyReply"}:
            text = raw.get("content")
            if not isinstance(text, str):
                text = str(text or "")
            if text:
                builder.assistant(text, timing=_consume_llm_timing())
        elif et == "LLMOutput":
            text = raw.get("content")
            if not isinstance(text, str):
                text = str(text or "")
            if text and _looks_like_code(text):
                pending_code = text
                builder.thought(text, timing=_consume_llm_timing())
            elif text:
                builder.assistant(text, timing=_consume_llm_timing())
        elif et in {"Reasoning", "Error", "Feedback"}:
            text = raw.get("content")
            if text:
                builder.thought(str(text), timing=_consume_llm_timing())
        elif et in {"ToolCallEvent", "ToolCall"}:
            pending_code = _emit_tool_pair(
                builder,
                raw,
                emitted_tools,
                pending_code=pending_code,
            )
            name = str(raw.get("name") or raw.get("tool") or "")
            if name == "return_result":
                last_return = raw
        elif et == "PythonOutput":
            pending_code = _emit_python_output(
                builder,
                raw,
                emitted_tools,
                pending_code=pending_code,
            )
        elif et == "LLMComplete":
            reason = raw.get("reasoning_content")
            if isinstance(reason, str) and reason.strip():
                builder.thought(reason, timing=_consume_llm_timing())
            # Proposed calls on the LLM row are not the execute span.
            # ToolCallEvent + PythonOutput own start/end when present.
            if has_vendor_tools:
                continue
            tool_calls = raw.get("tool_calls")
            if not isinstance(tool_calls, list):
                continue
            for call in tool_calls:
                if not isinstance(call, Mapping):
                    continue
                call_id = str(call.get("tool_call_id") or call.get("id") or "")
                if call_id and call_id in emitted_tools:
                    continue
                name = str(call.get("function_name") or call.get("name") or "tool")
                fake: dict[str, object] = {
                    "tool_call_id": call_id or f"nooa_llm_{builder.seq + 1}",
                    "name": name,
                    "arguments": parse_tool_args(call.get("arguments")),
                }
                pending_code = _emit_tool_pair(
                    builder,
                    fake,
                    emitted_tools,
                    pending_code=pending_code,
                )
                if name == "return_result":
                    last_return = fake
        else:
            builder.opaque(raw)

    has_assistant = any(ev.get("channel") == "assistant" for ev in builder.events)
    if last_return is not None and last_llm_elapsed and last_llm_elapsed > 0 and not has_assistant:
        payload = last_return.get("arguments")
        if payload is None:
            payload = last_return.get("result")
        text = stringify_value(payload) if payload is not None else ""
        if text:
            builder.assistant(text, timing=EventTiming(elapsed_ms=float(last_llm_elapsed)))
    return builder.events


def _emit_tool_pair(
    builder: TrajectoryEventBuilder,
    raw: Mapping[str, object],
    emitted_tools: set[str],
    *,
    pending_code: str | None,
) -> str | None:
    call_id = str(raw.get("tool_call_id") or raw.get("id") or f"nooa_tool_{builder.seq + 1}")
    name = str(raw.get("name") or raw.get("tool") or "tool")
    args = parse_tool_args(raw.get("arguments"))
    tool_kind = infer_tool_kind(name)
    if pending_code and not args and tool_kind == "execute":
        args = {"code": pending_code}
        pending_code = None
    timing = extract_timing(raw)
    if call_id not in emitted_tools:
        builder.tool_call(
            call_id,
            title=name,
            function_name=name,
            tool_kind=tool_kind,
            status="pending",
            args=args,
            timing=timing,
        )
        emitted_tools.add(call_id)
    else:
        builder.remember_tool_start(call_id, coerce_event_at(raw))
    if raw.get("result") is not None:
        result = raw["result"]
        update_timing = timing
        # Folded ToolCallEvent.timestamp is the start, not the end.
        if _event_type(raw) in {"ToolCallEvent", "ToolCall"}:
            start_iso = builder.tool_start_at(call_id)
            if "elapsed_ms" not in raw and "ended_at" not in raw:
                same_ts = update_timing.at == start_iso
                update_timing = EventTiming(
                    at=None if same_ts else update_timing.at,
                    started_at=start_iso or update_timing.started_at,
                    ended_at=None,
                    elapsed_ms=None if same_ts else update_timing.elapsed_ms,
                )
            elif start_iso:
                update_timing = EventTiming(
                    at=update_timing.at,
                    started_at=start_iso,
                    ended_at=update_timing.ended_at,
                    elapsed_ms=update_timing.elapsed_ms,
                )
        builder.observation(
            call_id,
            title=name,
            function_name=name,
            tool_kind=tool_kind,
            status="failed" if _is_error_result(result) else "completed",
            content=stringify_value(result),
            raw_output=result,
            timing=update_timing,
            derive_span=True,
        )
    return pending_code


def _emit_python_output(
    builder: TrajectoryEventBuilder,
    raw: Mapping[str, object],
    emitted_tools: set[str],
    *,
    pending_code: str | None,
) -> str | None:
    call_id = str(raw.get("tool_call_id") or f"nooa_py_{builder.seq + 1}")
    payload: dict[str, object] = {
        k: raw.get(k)
        for k in (
            "execution_status",
            "stdout",
            "stderr",
            "error",
            "value",
            "explicit_return",
        )
    }
    status = (
        "completed"
        if str(payload.get("execution_status") or "").lower()
        in {"", "none", "complete", "completed"}
        else "failed"
    )
    args: dict[str, object] = {}
    if pending_code:
        args = {"code": pending_code}
        pending_code = None
    timing = extract_timing(raw)
    if call_id not in emitted_tools:
        builder.tool_call(
            call_id,
            title="execute_python",
            function_name="execute_python",
            tool_kind="execute",
            status="pending",
            args=args,
            timing=timing,
        )
        emitted_tools.add(call_id)
    builder.observation(
        call_id,
        title="execute_python",
        function_name="execute_python",
        tool_kind="execute",
        status=status,
        content=_python_obs_text(payload),
        raw_output=payload,
        timing=timing,
        derive_span=True,
    )
    return pending_code


def _event_manager(agent: Any) -> Any | None:
    return getattr(agent, "event_manager", None)


def _iter_recorded(agent: Any) -> list[tuple[Any, Any]]:
    """Yield (tag, event) from active items, values, and backend.all_events()."""
    em = _event_manager(agent)
    if em is None:
        return []
    out: list[tuple[Any, Any]] = []
    items = getattr(em, "items", None)
    if callable(items):
        try:
            pairs = items()
        except _TAP_ERRORS:
            pairs = ()
        if isinstance(pairs, (list, tuple)):
            for pair in pairs:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    out.append((pair[0], pair[1]))
    values = getattr(em, "values", None)
    if callable(values):
        try:
            for ev in values() or ():
                out.append((getattr(ev, "tag", None), ev))
        except _TAP_ERRORS:
            ev = None
    backend = getattr(em, "_backend", None)
    all_events = getattr(backend, "all_events", None) if backend is not None else None
    if callable(all_events):
        try:
            for ev in all_events():
                out.append((getattr(ev, "tag", None), ev))
        except _TAP_ERRORS:
            return out
    return out


def _event_type(raw: Mapping[str, object]) -> str:
    for key in ("event_type", "type", "kind"):
        val = raw.get(key)
        if isinstance(val, str) and val:
            return val.rsplit(".", 1)[-1]
    return ""


def _safe_len(fn: Any, obj: Any = None) -> int | None:
    try:
        if obj is not None and callable(fn):
            return int(fn())
        if callable(fn):
            val = fn()
            return len(val) if not isinstance(val, int) else int(val)
    except _TAP_ERRORS:
        return None
    return None


def _event_to_dict(ev: Any) -> dict[str, object] | None:
    try:
        if isinstance(ev, Mapping):
            row: dict[str, object] | None = {str(k): v for k, v in ev.items()}
        elif hasattr(ev, "model_dump") and callable(ev.model_dump):
            dumped: Any = None
            with suppress(_TAP_ERRORS):
                dumped = ev.model_dump(mode="json")
            if not isinstance(dumped, dict):
                with suppress(_TAP_ERRORS):
                    dumped = ev.model_dump()
            row = _jsonable(dumped) if isinstance(dumped, dict) else None
        else:
            row = None
        if row is None:
            row = {
                "event_type": type(ev).__name__,
                "repr": str(ev)[:DEFAULT_TEXT_CLIP],
            }
        name = type(ev).__name__ if not isinstance(ev, Mapping) else _event_type(row)
        if name and "event_type" not in row:
            row["event_type"] = name
    except _TAP_ERRORS:
        return {"event_type": type(ev).__name__, "repr": str(ev)[:500]}
    else:
        return row


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "model_dump") and callable(value.model_dump):
        try:
            return _jsonable(value.model_dump(mode="json"))
        except _TAP_ERRORS:
            return str(value)
    if hasattr(value, "value") and not callable(value.value):
        try:
            return _jsonable(value.value)
        except _TAP_ERRORS:
            return str(value)
    return str(value)


def _row_key(row: Mapping[str, object]) -> str:
    eid = row.get("id")
    if eid:
        return f"id:{eid}"
    et = _event_type(row)
    tid = row.get("tool_call_id")
    if tid:
        return f"{et}:{tid}"
    return f"{et}:{row.get('tag')}:{id(row)}"


def _looks_like_code(text: str) -> bool:
    stripped = text.lstrip()
    if stripped.startswith("```"):
        return True
    needles = ("import ", "from ", "def ", "open(", "Path(", "json.", "print(")
    return any(n in text for n in needles) and "\n" in text


def _is_error_result(result: object) -> bool:
    if isinstance(result, Mapping):
        status = str(result.get("status") or result.get("execution_status") or "").lower()
        if status in {"error", "failed", "fail"}:
            return True
        if result.get("error"):
            return True
    return False


def _python_obs_text(payload: Mapping[str, object]) -> str:
    parts: list[str] = []
    stdout = payload.get("stdout")
    stderr = payload.get("stderr")
    error = payload.get("error")
    value = payload.get("value")
    if isinstance(stdout, str) and stdout:
        parts.append(stdout)
    if isinstance(stderr, str) and stderr:
        parts.append(stderr)
    if error:
        parts.append(str(error))
    if value is not None and not parts:
        parts.append(stringify_value(value))
    return "\n".join(parts)
