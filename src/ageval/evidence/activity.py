"""Append-only Attempt activity log (``ageval.activity/1``).

The parent process is the only writer. Every line is redacted, flushed, and
fsynced. A truncated final line is dropped. A broken line anywhere earlier
marks the log corrupt so recovery can seal ``activity_log_corrupt`` instead of
replaying a hole.

Implementation is split across cohesive submodules:
- ``activity_schema``: format constants, ``ActivityRecord``, payload validation
- ``activity_log``: ``ActivityLog`` persistence, locking, and query methods
- ``activity_projection``: wire tool-call formatting and message projection
- ``activity_scope``: ``ActivityScope`` per-invoke writer and tail recovery
"""

from __future__ import annotations

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.activity_projection import (
    WireFunction,
    WireToolCall,
    chat_messages_for_wire,
    openai_tool_calls,
    project_messages,
)
from ageval.evidence.activity_schema import (
    ACTIVITY_FORMAT,
    KINDS,
    STATUSES,
    ActivityPayload,
    ActivityRecord,
    canonical_digest,
    utc_now,
)
from ageval.evidence.activity_scope import ActivityScope, reconcile_inflight_tail

__all__ = [
    "ACTIVITY_FORMAT",
    "KINDS",
    "STATUSES",
    "ActivityLog",
    "ActivityPayload",
    "ActivityRecord",
    "ActivityScope",
    "WireFunction",
    "WireToolCall",
    "canonical_digest",
    "chat_messages_for_wire",
    "openai_tool_calls",
    "project_messages",
    "reconcile_inflight_tail",
    "utc_now",
]
