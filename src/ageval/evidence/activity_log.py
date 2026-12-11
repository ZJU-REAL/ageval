"""Append-only ``activity.jsonl`` reader, sole writer, and query surface."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ageval.config.errors import ConfigError
from ageval.evidence.activity_schema import (
    ACTIVITY_FORMAT,
    HEADER_MUTABLE,
    ActivityRecord,
    clean_activity_payload,
    parse_activity_record,
    raise_invalid,
    utc_now,
)
from ageval.model.errors import is_fatal_invoke_payload


def _float_or_zero(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value)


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
        cleaned = clean_activity_payload(kind, status, payload, sentinels=self.sentinels)
        with self._lock:
            seq = self._next_seq
            if prepare is not None:
                extra = prepare(seq)
                if extra:
                    merged = dict(cleaned)
                    merged.update(dict(extra))
                    cleaned = clean_activity_payload(kind, status, merged, sentinels=self.sentinels)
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
        unknown = set(fields) - HEADER_MUTABLE
        if unknown:
            raise_invalid(f"attempt header fields are fixed: {sorted(unknown)}")
        with self._lock:
            header = self.header()
            if header is None:
                raise_invalid("activity log has no attempt header")
            payload = dict(header.payload)
            payload.update(fields)
            cleaned = clean_activity_payload(
                "attempt", "completed", payload, sentinels=self.sentinels
            )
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
                cleaned = clean_activity_payload(
                    "session", record.status, payload, sentinels=self.sentinels
                )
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
                record = parse_activity_record(obj)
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


__all__ = ["ActivityLog"]
