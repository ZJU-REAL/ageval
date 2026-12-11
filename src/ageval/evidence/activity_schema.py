"""Schema constants, record model, and validation for ``ageval.activity/1``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, NoReturn

from ageval.config.errors import ERROR_INVALID_FORMAT, ConfigError
from ageval.evidence.redaction import redact_and_assert

ACTIVITY_FORMAT: Final[str] = "ageval.activity/1"
type ActivityPayload = dict[str, Any]

KINDS: Final[frozenset[str]] = frozenset(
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
STATUSES: Final[frozenset[str]] = frozenset({"in_flight", "delta", "completed", "aborted"})

# ``tool_call`` may be ``aborted`` when a replay-safe call is sent again.
ALLOWED_STATUS: Final[dict[str, frozenset[str]]] = {
    "attempt": frozenset({"completed"}),
    "session": frozenset({"completed"}),
    "invoke": frozenset({"in_flight", "completed"}),
    "model_turn": frozenset({"in_flight", "delta", "completed", "aborted"}),
    "tool_call": frozenset({"in_flight", "completed", "aborted"}),
    "compaction": frozenset({"in_flight", "completed"}),
    "phase": frozenset({"in_flight", "completed"}),
    "resume": frozenset({"completed"}),
}

REQUIRED_FIELDS: Final[dict[tuple[str, str], frozenset[str]]] = {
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
            "locked_config_digest",
            "resumed_under_digest",
            "lock_changed",
        }
    ),
}

HEADER_MUTABLE: Final[frozenset[str]] = frozenset(
    {"environment_handle", "environment_nonce", "environment_kind"}
)


def raise_invalid(message: str) -> NoReturn:
    raise ValueError(message)


def raise_bad_type(message: str) -> NoReturn:
    raise TypeError(message)


def utc_now() -> str:
    """UTC timestamp with millisecond precision and a ``Z`` suffix."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def canonical_digest(value: object) -> str:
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
    payload: ActivityPayload

    def as_dict(self) -> ActivityPayload:
        return {
            "format": self.format,
            "seq": self.seq,
            "at": self.at,
            "request_id": self.request_id,
            "kind": self.kind,
            "status": self.status,
            "payload": self.payload,
        }


def clean_activity_payload(
    kind: str,
    status: str,
    payload: Mapping[str, object],
    *,
    sentinels: Iterable[str] = (),
) -> ActivityPayload:
    """Validate kind/status/required keys and redact secrets from *payload*."""
    if kind not in KINDS:
        raise_invalid(f"unknown activity kind: {kind}")
    allowed = ALLOWED_STATUS[kind]
    if status not in allowed:
        raise_invalid(f"{kind} does not allow status {status}")
    cleaned = redact_and_assert(dict(payload), extra_sentinels=tuple(sentinels))
    if not isinstance(cleaned, dict):
        raise_bad_type("activity payload must be an object")
    missing = REQUIRED_FIELDS[(kind, status)] - set(cleaned)
    if missing:
        raise_invalid(f"activity {kind}/{status} missing {sorted(missing)}")
    return cleaned


def parse_activity_record(obj: Mapping[str, object]) -> ActivityRecord:
    """Parse and validate a deserialized JSON object into an ``ActivityRecord``."""
    if obj.get("format") != ACTIVITY_FORMAT:
        msg = f"activity format must be {ACTIVITY_FORMAT}"
        raise ConfigError(ERROR_INVALID_FORMAT, msg, location="/format")
    kind = obj.get("kind")
    status = obj.get("status")
    if not isinstance(kind, str) or kind not in KINDS:
        raise_invalid(f"unknown activity kind: {kind!r}")
    if not isinstance(status, str) or status not in ALLOWED_STATUS[kind]:
        raise_invalid(f"{kind} does not allow status {status!r}")
    seq = obj.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise_invalid(f"activity seq must be a positive int, got {seq!r}")
    request_id = obj.get("request_id")
    at = obj.get("at")
    payload = obj.get("payload")
    if not isinstance(request_id, str) or not request_id:
        raise_invalid("activity request_id is required")
    if not isinstance(at, str) or not at:
        raise_invalid("activity at is required")
    if not isinstance(payload, dict):
        raise_bad_type("activity payload must be an object")
    missing = REQUIRED_FIELDS[(kind, status)] - set(payload)
    if missing:
        raise_invalid(f"activity {kind}/{status} missing {sorted(missing)}")
    return ActivityRecord(
        format=ACTIVITY_FORMAT,
        seq=seq,
        at=at,
        request_id=request_id,
        kind=kind,
        status=status,
        payload=payload,
    )


__all__ = [
    "ACTIVITY_FORMAT",
    "ALLOWED_STATUS",
    "HEADER_MUTABLE",
    "KINDS",
    "REQUIRED_FIELDS",
    "STATUSES",
    "ActivityPayload",
    "ActivityRecord",
    "canonical_digest",
    "clean_activity_payload",
    "parse_activity_record",
    "raise_bad_type",
    "raise_invalid",
    "utc_now",
]
