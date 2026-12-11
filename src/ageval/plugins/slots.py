"""Slot vocabulary owned by the Attempt host.

Re-exports slot constants from ``ageval.runtime.slots`` and adds
``get_slot_kind`` with plugin error typing.
"""

from __future__ import annotations

from ageval.runtime.slots import (
    AFTER_AGENT_CLOSE,
    AFTER_AGENT_INVOKE,
    AFTER_AGENT_OPEN,
    AFTER_ENVIRONMENT,
    AFTER_ENVIRONMENT_READY,
    AFTER_EVALUATE,
    AFTER_RUN,
    ALL_SLOTS,
    BEFORE_AGENT_CLOSE,
    BEFORE_AGENT_INVOKE,
    BEFORE_AGENT_OPEN,
    BEFORE_ENVIRONMENT,
    BEFORE_EVALUATE,
    BEFORE_RUN,
    CLEANUP_REPORT,
    DEFAULT_PRIORITY,
    ENVIRONMENT,
    ENVIRONMENT_SETUP,
    EVALUATION_RUNTIME,
    EXCLUSIVE_SLOTS,
    EXECUTOR,
    FAIL_OPEN_SLOTS,
    NORMALIZE_AGENT_RESULT,
    REQUIRED_EXCLUSIVE_SLOTS,
    SLOT_KINDS,
    SUMMARY_ENRICH,
    TRAJECTORY_COLLECT,
    TRAJECTORY_ENRICH,
    TRAJECTORY_SEAL,
    SlotKind,
    is_fail_open,
    is_slot,
)


def get_slot_kind(slot: str) -> SlotKind:
    if slot not in SLOT_KINDS:
        from ageval.plugins.errors import UnknownExtensionSlotError

        raise UnknownExtensionSlotError(
            f"unknown extension slot: {slot!r}",
            kind="unknown_extension_slot",
        )
    return SLOT_KINDS[slot]


__all__ = [
    "AFTER_AGENT_CLOSE",
    "AFTER_AGENT_INVOKE",
    "AFTER_AGENT_OPEN",
    "AFTER_ENVIRONMENT",
    "AFTER_ENVIRONMENT_READY",
    "AFTER_EVALUATE",
    "AFTER_RUN",
    "ALL_SLOTS",
    "BEFORE_AGENT_CLOSE",
    "BEFORE_AGENT_INVOKE",
    "BEFORE_AGENT_OPEN",
    "BEFORE_ENVIRONMENT",
    "BEFORE_EVALUATE",
    "BEFORE_RUN",
    "CLEANUP_REPORT",
    "DEFAULT_PRIORITY",
    "ENVIRONMENT",
    "ENVIRONMENT_SETUP",
    "EVALUATION_RUNTIME",
    "EXCLUSIVE_SLOTS",
    "EXECUTOR",
    "FAIL_OPEN_SLOTS",
    "NORMALIZE_AGENT_RESULT",
    "REQUIRED_EXCLUSIVE_SLOTS",
    "SUMMARY_ENRICH",
    "TRAJECTORY_COLLECT",
    "TRAJECTORY_ENRICH",
    "TRAJECTORY_SEAL",
    "SlotKind",
    "get_slot_kind",
    "is_fail_open",
    "is_slot",
]
