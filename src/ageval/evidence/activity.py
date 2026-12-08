"""Append-only Attempt activity log (``ageval.activity/1``).

The parent process is the only writer. Every line is redacted, flushed, and
fsynced. A truncated final line is dropped. A broken line anywhere earlier
marks the log corrupt so recovery can seal ``activity_log_corrupt`` instead of
replaying a hole.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, TypedDict

from ageval.config.errors import ERROR_INVALID_FORMAT, ConfigError
from ageval.evidence.redaction import redact_and_assert
from ageval.model.errors import is_fatal_invoke_payload

ACTIVITY_FORMAT = "ageval.activity/1"

KINDS = frozenset(
    {
        "attempt",
        "session",
        "invoke",
        "model_turn",
        "tool_call",
        "compaction",
        "phase",
        "resume",
    }
)
STATUSES = frozenset({"in_flight", "delta", "completed", "aborted"})

# ``tool_call`` may be ``aborted`` when a replay-safe call is sent again.
_ALLOWED_STATUS: dict[str, frozenset[str]] = {
    "attempt": frozenset({"completed"}),
    "session": frozenset({"completed"}),
    "invoke": frozenset({"in_flight", "completed"}),
    "model_turn": frozenset({"in_flight", "delta", "completed", "aborted"}),
    "tool_call": frozenset({"in_flight", "completed", "aborted"}),
    "compaction": frozenset({"in_flight", "completed"}),
    "phase": frozenset({"in_flight", "completed"}),
    "resume": frozenset({"completed"}),
}

_REQUIRED: dict[tuple[str, str], frozenset[str]] = {
    ("attempt", "completed"): frozenset(
        {
            "run_id",
            "trial_id",
            "attempt_id",
            "task_id",
            "attempt_index",
            "suite_run_id",
            "locked_config_digest",
            "environment_kind",
            "environment_nonce",
            "environment_handle",
        }
    ),
    ("session", "completed"): frozenset(
        {
            "session_id",
            "profile_id",
            "actor_id",
            "environment",
            "executor_kind",
            "native_session_id",
        }
    ),
    ("invoke", "in_flight"): frozenset(
        {
            "session_id",
            "turn_index",
            "prompt",
            "tools_digest",
            "messages_digest",
            "explicit_messages",
        }
    ),
    ("invoke", "completed"): frozenset(
        {
            "session_id",
            "turn_index",
            "ok",
            "text",
            "structured",
            "tool_calls",
            "usage",
            "error",
            "checkpoint_seq",
        }
    ),
    ("model_turn", "in_flight"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "step_index",
            "delta_messages",
            "system_section_deltas",
        }
    ),
    ("model_turn", "delta"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "step_index",
            "channel",
            "text",
        }
    ),
    ("model_turn", "completed"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "step_index",
            "assistant_text",
            "thought",
            "tool_calls",
            "usage",
            "stop_reason",
        }
    ),
    ("model_turn", "aborted"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "step_index",
            "partial_text",
            "partial_thought",
            "reason",
        }
    ),
    ("tool_call", "in_flight"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "tool_call_id",
            "tool_name",
            "tool_kind",
            "arguments",
            "replay_safe",
            "system_effect",
            "timeout_sec",
            "deadline_utc",
        }
    ),
    ("tool_call", "completed"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "tool_call_id",
            "outcome",
            "exit_code",
            "content",
            "stderr",
            "raw_output",
            "checkpoint_seq",
        }
    ),
    ("tool_call", "aborted"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "tool_call_id",
            "reason",
        }
    ),
    ("compaction", "in_flight"): frozenset({"session_id", "invoke_request_id", "source"}),
    ("compaction", "completed"): frozenset(
        {
            "session_id",
            "invoke_request_id",
            "source",
            "replaces_through_seq",
            "summary_messages",
            "native_journal_rel",
            "usage",
            "checkpoint_seq",
        }
    ),
    ("phase", "in_flight"): frozenset({"phase"}),
    ("phase", "completed"): frozenset({"phase", "elapsed_ms", "limit_reached", "checkpoint_seq"}),
    ("resume", "completed"): frozenset(
        {
            "previous_status",
            "archived_result",
            "archived_trajectory",
            "locked_config_digest",
            "resumed_under_digest",
            "lock_changed",
        }
    ),
}

_HEADER_MUTABLE = frozenset({"environment_handle", "environment_nonce", "environment_kind"})


def _invalid(message: str) -> NoReturn:
    raise ValueError(message)


def _bad_type(message: str) -> NoReturn:
    raise TypeError(message)


def utc_now() -> str:
    """UTC timestamp with millisecond precision and a ``Z`` suffix."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def canonical_digest(value: Any) -> str:
    """Stable ``sha256:`` digest of a JSON value. ``None`` digests as ``null``."""
    if value is None:
        raw = b"null"
    else:
        raw = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class ActivityRecord:
    """One validated ``activity.jsonl`` line."""

    format: str
    seq: int
    at: str
    request_id: str
    kind: str
    status: str
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "seq": self.seq,
            "at": self.at,
            "request_id": self.request_id,
            "kind": self.kind,
            "status": self.status,
            "payload": self.payload,
        }


class ActivityLog:
    """Reader and sole writer for one Attempt's ``activity.jsonl``."""

    def __init__(self, path: Path, *, sentinels: Iterable[str] = ()) -> None:
        self.path = path
        self.sentinels = tuple(s for s in sentinels if s)
        self.records: list[ActivityRecord] = []
        self.facts: list[str] = []
        self.corrupt: str | None = None
        self._next_seq = 1
        self._lock = threading.Lock()

    @classmethod
    def open(cls, path: Path, *, sentinels: Iterable[str] = ()) -> ActivityLog:
        log = cls(path, sentinels=sentinels)
        log._load()
        return log

    @property
    def is_empty(self) -> bool:
        return not self.records and self.corrupt is None

    def header(self) -> ActivityRecord | None:
        for record in self.records:
            if record.seq == 1 and record.kind == "attempt":
                return record
        return None

    def append(
        self,
        *,
        request_id: str,
        kind: str,
        status: str,
        payload: Mapping[str, Any],
        prepare: Callable[[int], Mapping[str, Any]] | None = None,
    ) -> ActivityRecord:
        """Append one line. ``prepare(seq)`` may capture a checkpoint first.

        The line is written only after ``prepare`` returns. A failure there
        leaves the log unchanged.
        """
        cleaned = self._clean_payload(kind, status, payload)
        with self._lock:
            seq = self._next_seq
            if prepare is not None:
                extra = prepare(seq)
                if extra:
                    merged = dict(cleaned)
                    merged.update(dict(extra))
                    cleaned = self._clean_payload(kind, status, merged)
            record = ActivityRecord(
                format=ACTIVITY_FORMAT,
                seq=seq,
                at=utc_now(),
                request_id=request_id,
                kind=kind,
                status=status,
                payload=cleaned,
            )
            self._write_line(record)
            self.records.append(record)
            self._next_seq = seq + 1
            return record

    def update_attempt_header(self, **fields: Any) -> ActivityRecord:
        """Rewrite the seq-1 attempt line after the environment handle is known."""
        unknown = set(fields) - _HEADER_MUTABLE
        if unknown:
            _invalid(f"attempt header fields are fixed: {sorted(unknown)}")
        with self._lock:
            header = self.header()
            if header is None:
                _invalid("activity log has no attempt header")
            payload = dict(header.payload)
            payload.update(fields)
            cleaned = self._clean_payload("attempt", "completed", payload)
            updated = ActivityRecord(
                format=header.format,
                seq=header.seq,
                at=header.at,
                request_id=header.request_id,
                kind=header.kind,
                status=header.status,
                payload=cleaned,
            )
            self.records[0] = updated
            self._rewrite_all()
            return updated

    def update_session_native_id(self, session_id: str, native_session_id: str) -> None:
        """Fill ``native_session_id`` once the engine has opened its session."""
        with self._lock:
            for index, record in enumerate(self.records):
                if record.kind != "session" or record.payload.get("session_id") != session_id:
                    continue
                payload = dict(record.payload)
                payload["native_session_id"] = native_session_id
                cleaned = self._clean_payload("session", record.status, payload)
                self.records[index] = ActivityRecord(
                    format=record.format,
                    seq=record.seq,
                    at=record.at,
                    request_id=record.request_id,
                    kind=record.kind,
                    status=record.status,
                    payload=cleaned,
                )
                self._rewrite_all()
                return

    def has_completed_phase(self, phase: str) -> bool:
        return any(
            record.kind == "phase"
            and record.status == "completed"
            and record.payload.get("phase") == phase
            for record in self.records
        )

    def has_phase_status(self, phase: str, status: str) -> bool:
        return any(
            record.kind == "phase"
            and record.status == status
            and record.payload.get("phase") == phase
            for record in self.records
        )

    def records_for(self, *, kind: str, request_id: str) -> list[ActivityRecord]:
        return [
            record
            for record in self.records
            if record.kind == kind and record.request_id == request_id
        ]

    def latest_status(self, *, kind: str, request_id: str) -> str | None:
        found = self.records_for(kind=kind, request_id=request_id)
        if not found:
            return None
        return found[-1].status

    def admitted_run_invoke_count(self) -> int:
        """Invokes admitted before ``seal_run`` completed. In-flight counts once.

        A fatal completed invoke is the step that resume sends again. It does
        not keep its old quota slot; the retry consumes one logical slot.
        """
        seal_seq = self._seal_run_seq()
        latest: dict[str, ActivityRecord] = {}
        for record in self.records:
            if record.kind != "invoke":
                continue
            if record.status not in {"in_flight", "completed"}:
                continue
            if seal_seq is not None and record.seq > seal_seq:
                continue
            if record.payload.get("inherited") is True:
                continue
            latest[record.request_id] = record
        return sum(
            1
            for record in latest.values()
            if not (record.status == "completed" and is_fatal_invoke_payload(record.payload))
        )

    def invoke_already_admitted(self, request_id: str) -> bool:
        return any(
            record.kind == "invoke" and record.request_id == request_id for record in self.records
        )

    def phase_elapsed_ms(self, phase: str) -> float:
        """Active milliseconds already spent in ``phase``, from the log."""
        best = 0.0
        in_phase = False
        for record in self.records:
            if record.payload.get("inherited") is True:
                continue
            if record.kind == "phase" and record.payload.get("phase") == phase:
                if record.status == "in_flight":
                    in_phase = True
                elif record.status == "completed":
                    best = max(best, _float_or_zero(record.payload.get("elapsed_ms")))
                    in_phase = False
                continue
            if in_phase:
                best = max(best, _float_or_zero(record.payload.get("elapsed_ms")))
        return best

    def last_checkpoint_seq(self) -> int | None:
        best: int | None = None
        for record in self.records:
            if record.status != "completed":
                continue
            raw = record.payload.get("checkpoint_seq")
            if isinstance(raw, int) and not isinstance(raw, bool):
                best = raw if best is None else max(best, raw)
        return best

    def last_completed_env_seq(self) -> int | None:
        """Activity seq of the last line that published a checkpoint cursor."""
        return self.last_checkpoint_seq()

    def inflight_tool_deadline(self) -> str | None:
        step = self.open_inflight(kinds=frozenset({"tool_call"}))
        if step is None:
            return None
        raw = step.payload.get("deadline_utc")
        return raw if isinstance(raw, str) and raw else None

    def matches_inflight_tool(self, request_id: str) -> bool:
        return self.latest_status(kind="tool_call", request_id=request_id) == "in_flight"

    def open_inflight(
        self,
        *,
        kinds: frozenset[str],
        session_id: str | None = None,
        invoke_request_id: str | None = None,
    ) -> ActivityRecord | None:
        """Latest in-flight step of ``kinds`` that has no later terminal line."""
        terminal: set[str] = set()
        for record in self.records:
            if record.kind not in kinds:
                continue
            if record.status in {"completed", "aborted"}:
                terminal.add(record.request_id)
        chosen: ActivityRecord | None = None
        for record in self.records:
            if record.kind not in kinds or record.status != "in_flight":
                continue
            if record.request_id in terminal:
                continue
            if session_id is not None and record.payload.get("session_id") != session_id:
                continue
            if invoke_request_id is not None:
                if record.kind == "invoke" and record.request_id != invoke_request_id:
                    continue
                if record.kind != "invoke" and record.payload.get("invoke_request_id") != (
                    invoke_request_id
                ):
                    continue
            chosen = record
        return chosen

    def completed_system_effect_tools(self) -> list[ActivityRecord]:
        flagged = {
            record.request_id
            for record in self.records
            if record.kind == "tool_call"
            and record.status == "in_flight"
            and record.payload.get("system_effect") is True
        }
        return [
            record
            for record in self.records
            if record.kind == "tool_call"
            and record.status == "completed"
            and record.request_id in flagged
        ]

    def session_record(self, session_id: str) -> ActivityRecord | None:
        for record in self.records:
            if record.kind == "session" and record.payload.get("session_id") == session_id:
                return record
        return None

    def _seal_run_seq(self) -> int | None:
        for record in self.records:
            if (
                record.kind == "phase"
                and record.status == "completed"
                and record.payload.get("phase") == "seal_run"
            ):
                return record.seq
        return None

    def _clean_payload(self, kind: str, status: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if kind not in KINDS:
            _invalid(f"unknown activity kind: {kind}")
        allowed = _ALLOWED_STATUS[kind]
        if status not in allowed:
            _invalid(f"{kind} does not allow status {status}")
        cleaned = redact_and_assert(dict(payload), extra_sentinels=self.sentinels)
        if not isinstance(cleaned, dict):
            _bad_type("activity payload must be an object")
        missing = _REQUIRED[(kind, status)] - set(cleaned)
        if missing:
            _invalid(f"activity {kind}/{status} missing {sorted(missing)}")
        return cleaned

    def _load(self) -> None:
        if not self.path.is_file():
            return
        raw = self.path.read_bytes()
        if not raw:
            return
        text = raw.decode("utf-8")
        missing_newline = not text.endswith("\n")
        lines = text.splitlines()
        if missing_newline and lines:
            lines = lines[:-1]
            self._note_truncated()
        parsed: list[ActivityRecord] = []
        for index, line in enumerate(lines):
            if not line.strip():
                self.corrupt = f"blank activity line {index + 1}"
                self.records = parsed
                self._next_seq = len(parsed) + 1
                return
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                if index == len(lines) - 1:
                    self._note_truncated()
                    break
                self.corrupt = f"activity line {index + 1} is not json"
                self.records = parsed
                self._next_seq = len(parsed) + 1
                return
            if not isinstance(obj, dict):
                self.corrupt = f"activity line {index + 1} is not an object"
                self.records = parsed
                self._next_seq = len(parsed) + 1
                return
            try:
                record = _parse_record(obj)
            except ConfigError:
                raise
            except (TypeError, ValueError) as exc:
                self.corrupt = str(exc)
                self.records = parsed
                self._next_seq = len(parsed) + 1
                return
            if record.seq != len(parsed) + 1:
                self.corrupt = f"activity seq {record.seq} is not {len(parsed) + 1}"
                self.records = parsed
                self._next_seq = len(parsed) + 1
                return
            parsed.append(record)
        self.records = parsed
        self._next_seq = len(parsed) + 1

    def _note_truncated(self) -> None:
        if "recovery_tail_truncated" not in self.facts:
            self.facts.append("recovery_tail_truncated")

    def _write_line(self, record: ActivityRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record.as_dict(), sort_keys=True, ensure_ascii=False, default=str)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _rewrite_all(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp.{os.getpid()}")
        body = "".join(
            json.dumps(record.as_dict(), sort_keys=True, ensure_ascii=False, default=str) + "\n"
            for record in self.records
        )
        tmp.write_text(body, encoding="utf-8")
        with tmp.open("a", encoding="utf-8") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)


def _parse_record(obj: Mapping[str, Any]) -> ActivityRecord:
    if obj.get("format") != ACTIVITY_FORMAT:
        msg = f"activity format must be {ACTIVITY_FORMAT}"
        raise ConfigError(ERROR_INVALID_FORMAT, msg, location="/format")
    kind = obj.get("kind")
    status = obj.get("status")
    if not isinstance(kind, str) or kind not in KINDS:
        _invalid(f"unknown activity kind: {kind!r}")
    if not isinstance(status, str) or status not in _ALLOWED_STATUS[kind]:
        _invalid(f"{kind} does not allow status {status!r}")
    seq = obj.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        _invalid(f"activity seq must be a positive int, got {seq!r}")
    request_id = obj.get("request_id")
    at = obj.get("at")
    payload = obj.get("payload")
    if not isinstance(request_id, str) or not request_id:
        _invalid("activity request_id is required")
    if not isinstance(at, str) or not at:
        _invalid("activity at is required")
    if not isinstance(payload, dict):
        _bad_type("activity payload must be an object")
    missing = _REQUIRED[(kind, status)] - set(payload)
    if missing:
        _invalid(f"activity {kind}/{status} missing {sorted(missing)}")
    return ActivityRecord(
        format=ACTIVITY_FORMAT,
        seq=seq,
        at=at,
        request_id=request_id,
        kind=kind,
        status=status,
        payload=payload,
    )


def _float_or_zero(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value)


_TOOL_RESULT_ROLES = frozenset({"tool", "function"})


def _provider_tool_id(raw: Mapping[str, Any]) -> str:
    for key in ("id", "tool_call_id", "call_id"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _arguments_text(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False)
    return "{}"


class _WireFunction(TypedDict):
    name: str
    arguments: str


class _WireToolCall(TypedDict):
    id: str
    type: str
    function: _WireFunction


def openai_tool_calls(raw: object) -> list[_WireToolCall]:
    """Recorded calls or miniswe actions → OpenAI ``tool_calls`` rows.

    A row without a provider id is skipped. Local ``bash_N`` ids are not invented.
    """
    if not isinstance(raw, list):
        return []
    out: list[_WireToolCall] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        call_id = _provider_tool_id(item)
        if not call_id:
            continue
        function = item.get("function")
        name = ""
        arguments: object = None
        if isinstance(function, Mapping) and function.get("name"):
            name = str(function["name"])
            arguments = function.get("arguments")
        elif isinstance(item.get("name"), str) and str(item.get("name") or "").strip():
            name = str(item["name"]).strip()
            arguments = item.get("arguments")
        elif "command" in item or item.get("tool_call_id"):
            name = "bash"
            command = item.get("command")
            arguments = {"command": command if isinstance(command, str) else ""}
        if not name:
            continue
        out.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": _arguments_text(arguments)},
            }
        )
    return out


def chat_messages_for_wire(messages: object) -> Any:
    """Copy chat messages into the shape a provider accepts.

    Recorded assistant turns may be ``{role, content, extra.actions}``. Stripping
    ``extra`` before the HTTP body leaves no ``tool_calls``, and providers that
    reject assistant prefill then return 400. This attaches real OpenAI
    ``tool_calls`` and drops ``extra`` on the copy that is sent.
    """
    if not isinstance(messages, list):
        return messages
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name"}
    out: list[Any] = []
    for item in messages:
        if not isinstance(item, dict):
            out.append(item)
            continue
        copied = {key: value for key, value in item.items() if key in allowed}
        if copied.get("role") == "assistant":
            wire = openai_tool_calls(item.get("tool_calls"))
            if not wire:
                extra = item.get("extra")
                actions = extra.get("actions") if isinstance(extra, dict) else None
                wire = openai_tool_calls(actions)
            if wire:
                copied["tool_calls"] = wire
        out.append(copied)
    return out


def project_messages(records: list[ActivityRecord], session_id: str) -> list[dict[str, Any]]:
    """Fold one session's log into a message list, honoring compaction.

    Each completed tool result is emitted once. Its ``tool_call_id`` is the
    provider id on the preceding assistant message, paired in order. The next
    model turn's in-flight tail is the same result again and is not copied.
    """
    session = [record for record in records if record.payload.get("session_id") == session_id]
    skip_through = 0
    out: list[dict[str, Any]] = []
    compactions = [
        record for record in session if record.kind == "compaction" and record.status == "completed"
    ]
    if compactions:
        last = compactions[-1]
        raw_skip = last.payload.get("replaces_through_seq")
        if isinstance(raw_skip, int) and not isinstance(raw_skip, bool):
            skip_through = raw_skip
        summary = last.payload.get("summary_messages")
        if isinstance(summary, list):
            out.extend(dict(item) for item in summary if isinstance(item, dict))
    inflight_delta = {
        record.request_id: record
        for record in session
        if record.kind == "model_turn" and record.status == "in_flight"
    }
    pending_ids: list[str] = []
    pending_index = 0
    tools_since_assistant = 0
    for record in session:
        if record.seq <= skip_through or record.status != "completed":
            continue
        if record.kind == "model_turn":
            delta = inflight_delta.get(record.request_id)
            if delta is not None:
                messages = delta.payload.get("delta_messages")
                if isinstance(messages, list):
                    for item in messages:
                        if not isinstance(item, dict):
                            continue
                        role = str(item.get("role") or "")
                        if tools_since_assistant > 0 and role in _TOOL_RESULT_ROLES:
                            continue
                        out.append(dict(item))
            assistant: dict[str, Any] = {
                "role": "assistant",
                "content": record.payload.get("assistant_text") or "",
            }
            thought = record.payload.get("thought")
            if isinstance(thought, str) and thought:
                assistant["thought"] = thought
            wire = openai_tool_calls(record.payload.get("tool_calls"))
            if wire:
                assistant["tool_calls"] = wire
            out.append(assistant)
            pending_ids = [str(call["id"]) for call in wire]
            pending_index = 0
            tools_since_assistant = 0
        elif record.kind == "tool_call":
            call_id = record.payload.get("tool_call_id")
            if pending_index < len(pending_ids):
                call_id = pending_ids[pending_index]
                pending_index += 1
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": record.payload.get("content") or "",
                }
            )
            tools_since_assistant += 1
    return out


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
        delta_messages: list[dict[str, Any]],
        *,
        system_section_deltas: dict[str, Any] | None = None,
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
        tool_calls: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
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
                    "usage": usage,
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
        payload: dict[str, Any] = self._with_elapsed(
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
        summary_messages: list[dict[str, Any]] | None = None,
        native_journal_rel: str | None = None,
        usage: dict[str, Any] | None = None,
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
                    "usage": usage,
                    "checkpoint_seq": checkpoint_seq,
                }
            ),
            prepare=prepare,
        )

    def _with_elapsed(self, payload: dict[str, Any]) -> dict[str, Any]:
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
            _invalid(f"no in-flight activity record {request_id}")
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
        _invalid(f"cannot abort activity kind {inflight.kind}")

    def project_messages(self) -> list[dict[str, Any]]:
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
