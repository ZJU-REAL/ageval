"""Map ACP session/update events to ``ageval.trajectory.event/1``.

Does not write ``trajectory.jsonl``. Tool fold lives in the
Core writer after this mapping.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Literal

from ageval.evidence.trajectory import (
    TrajectoryEvent,
    TrajectoryEventBuilder,
    extract_timing,
)

_SOURCE = "acp"


def acp_session_events_to_ageval(
    events: Sequence[Mapping[str, object]],
) -> list[TrajectoryEvent]:
    """Translate ACP client events into the Core-owned trajectory contract."""
    builder = TrajectoryEventBuilder(source=_SOURCE)
    longest_title: dict[str, str] = {}
    had_raw_input: set[str] = set()
    tool_kind_by_id: dict[str, str] = {}

    for raw in events:
        if not isinstance(raw, Mapping):
            continue
        raw_sid = raw.get("session_id")
        sid = raw_sid if isinstance(raw_sid, str) else None

        if raw.get("type") == "permission_decision":
            builder.permission(
                session_id=sid,
                outcome=raw.get("outcome"),
                option_id=raw.get("option_id"),
                policy=raw.get("policy"),
            )
            continue

        channel = raw.get("channel")
        text = raw.get("text")
        if channel in {"thought", "assistant"} and isinstance(text, str):
            text_channel: Literal["thought", "assistant"] = (
                "thought" if channel == "thought" else "assistant"
            )
            builder.text(
                text_channel,
                text,
                session_id=sid,
                timing=extract_timing(raw, at_sources=(raw,)),
            )
            # A session_update may also carry a tool payload; fall through.

        raw_upd = raw.get("update")
        upd: Mapping[str, object] = raw_upd if isinstance(raw_upd, Mapping) else {}
        su = _session_update_name(raw, upd)
        if su not in {"tool_call", "tool_call_update"}:
            continue

        call_id = _tool_call_id(raw, upd)
        if not call_id:
            continue

        title_raw = upd.get("title") if isinstance(upd.get("title"), str) else raw.get("title")
        title = title_raw if isinstance(title_raw, str) else None
        kind = upd.get("kind") if upd.get("kind") is not None else raw.get("kind")
        status = upd.get("status") if upd.get("status") is not None else raw.get("status")
        raw_input = upd.get("rawInput") if "rawInput" in upd else upd.get("raw_input")
        raw_output = upd.get("rawOutput") if "rawOutput" in upd else upd.get("raw_output")
        locations = upd.get("locations") if "locations" in upd else raw.get("locations")
        content_text = _stringify_tool_output(raw_output, upd.get("content"))
        term = _terminal_meta_text(upd)
        if term:
            content_text = term if not content_text else f"{content_text}\n\n{term}"

        args: dict[str, object] | None = None
        if raw_input is not None:
            args = (
                {str(k): v for k, v in raw_input.items()}
                if isinstance(raw_input, Mapping)
                else {"value": raw_input}
            )
            had_raw_input.add(call_id)
        elif loc_args := _args_from_locations(locations):
            args = loc_args
            had_raw_input.add(call_id)
        if title and title.strip():
            prev_t = longest_title.get(call_id)
            if prev_t is None or len(title) >= len(prev_t):
                longest_title[call_id] = title
        if isinstance(kind, str) and kind:
            tool_kind_by_id[call_id] = kind

        function_name = _resolve_tool_name(kind if isinstance(kind, str) else None, title)
        meta = _update_meta(upd)
        timing = extract_timing(upd, meta, raw, at_sources=(raw,))
        tool_kind_str = kind if isinstance(kind, str) else (str(kind) if kind is not None else None)
        status_str = (
            status if isinstance(status, str) else (str(status) if status is not None else None)
        )
        emit = builder.tool_call if su == "tool_call" else builder.observation
        emit(
            call_id,
            session_id=sid,
            title=title,
            function_name=function_name,
            tool_kind=tool_kind_str,
            status=status_str,
            args=args,
            content=content_text,
            raw_output=raw_output,
            timing=timing,
            include_null_fields=True,
        )

    # Codex READ/list and Pi execute often omit rawInput: path lives in
    # locations or title (``Read file '/x'``, ``List files in 'workspace'``).
    for ev in builder.events:
        if ev.get("kind") != "tool":
            continue
        call_id = ev.get("tool_call_id")
        if not isinstance(call_id, str) or call_id in had_raw_input:
            continue
        if ev.get("args") not in (None, {}):
            continue
        title = longest_title.get(call_id)
        kind_l = (tool_kind_by_id.get(call_id) or "").lower()
        filled = _args_from_title(title if isinstance(title, str) else None, kind_l)
        if filled is None:
            continue
        ev["args"] = filled
        if not ev.get("title") and isinstance(title, str):
            ev["title"] = title
    return builder.events


def _update_meta(upd: Mapping[str, object]) -> Mapping[str, object] | None:
    meta = upd.get("_meta")
    if isinstance(meta, Mapping):
        return meta
    field_meta = upd.get("field_meta")
    return field_meta if isinstance(field_meta, Mapping) else None


def _session_update_name(ev: Mapping[str, object], upd: Mapping[str, object]) -> str:
    su = upd.get("sessionUpdate") or upd.get("session_update")
    if isinstance(su, str) and su:
        return su.lower().replace("-", "_")
    ut = ev.get("update_type")
    if isinstance(ut, str) and ut:
        compact = ut.lower().replace("_", "")
        if "toolcallprogress" in compact or "toolcallupdate" in compact:
            return "tool_call_update"
        if "toolcallstart" in compact or (
            "toolcall" in compact and "update" not in compact and "progress" not in compact
        ):
            return "tool_call"
    return ""


def _args_from_locations(locations: object) -> dict[str, object] | None:
    if not isinstance(locations, list) or not locations:
        return None
    paths: list[str] = []
    line: int | None = None
    for loc in locations:
        if not isinstance(loc, Mapping):
            continue
        path = loc.get("path")
        if isinstance(path, str) and path.strip():
            paths.append(path.strip())
        raw_line = loc.get("line")
        if isinstance(raw_line, int) and not isinstance(raw_line, bool):
            line = raw_line
    if not paths:
        return None
    if len(paths) == 1:
        out: dict[str, object] = {"path": paths[0]}
        if line is not None:
            out["line"] = line
        return out
    return {"paths": paths}


def _args_from_title(title: str | None, kind: str) -> dict[str, object] | None:
    if not isinstance(title, str) or not title.strip():
        return None
    text = title.strip()
    for prefix in ("Read file ", "Edit file ", "Write file ", "Deleted file "):
        if text.startswith(prefix):
            path = text[len(prefix) :].strip().strip("'\"")
            return {"path": path} if path else None
    if text.startswith("List files in "):
        path = text[len("List files in ") :].strip().strip("'\"")
        return {"path": path} if path else None
    if text == "List files":
        return {"path": "."}
    if kind in {"execute", "other", ""}:
        return {"command": text}
    if kind == "search":
        return {"query": text}
    return None


def _tool_call_id(ev: Mapping[str, object], upd: Mapping[str, object]) -> str | None:
    for src in (upd, ev):
        for key in ("toolCallId", "tool_call_id"):
            val = src.get(key)
            if isinstance(val, str) and val:
                return val
    return None


def _resolve_tool_name(kind: str | None, title: str | None) -> str:
    if isinstance(kind, str) and kind and kind != "other":
        return kind
    if isinstance(title, str) and title.strip():
        return title.strip().splitlines()[0]
    return "tool"


def _extract_text_from_content(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_extract_text_from_content(item) for item in content)
    if isinstance(content, Mapping):
        if content.get("type") == "terminal":
            return ""
        text = content.get("text")
        if isinstance(text, str):
            return text
        nested = content.get("content")
        if nested is not None:
            return _extract_text_from_content(nested)
        if content.get("type") == "diff" or "newText" in content or "new_text" in content:
            path = content.get("path") or ""
            new = content.get("newText") if "newText" in content else content.get("new_text")
            if isinstance(new, str):
                return f"[diff {path}]\n{new}"
            return f"[diff {path}]".strip() if path else ""
    return ""


def _stringify_tool_output(raw_output: object, content: object) -> str | None:
    if isinstance(raw_output, Mapping):
        for key in ("output", "formatted_output", "aggregated_output"):
            value = raw_output.get(key)
            if isinstance(value, str) and value:
                return value
        if any(key in raw_output for key in ("stdout", "stderr", "exit_code", "status")):
            return json.dumps(raw_output, ensure_ascii=False, sort_keys=True)
    elif raw_output is not None:
        return str(raw_output)
    text = _extract_text_from_content(content)
    return text or None


def _terminal_meta_text(upd: Mapping[str, object]) -> str | None:
    meta = _update_meta(upd)
    if meta is None:
        return None
    term = meta.get("terminal_output")
    if isinstance(term, Mapping):
        data = term.get("data")
        if isinstance(data, str) and data:
            return data
    return None
