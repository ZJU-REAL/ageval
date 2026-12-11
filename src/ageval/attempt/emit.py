"""Chain slot execution.

A chain is onion middleware: each handler gets ``(ctx, value, nxt)`` and may
rewrite the value, short-circuit by not awaiting ``nxt``, or raise. Ordering
came from the lock, not from runtime discovery.

Failure policy is per slot: reporting slots are fail-open (recorded, stepped
over); everything on the critical path fails its phase.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ageval.plugins.protocol import HandlerRef
from ageval.plugins.slots import is_fail_open, is_slot
from ageval.runtime.chains import run_chain, run_handlers


async def emit(ctx: Any, slot: str, value: Any = None) -> Any:
    """Run the locked chain for *slot* and return the (possibly rewritten) value."""
    if not is_slot(slot):
        from ageval.plugins.errors import UnknownExtensionSlotError

        raise UnknownExtensionSlotError(
            f"unknown extension slot: {slot!r}",
            kind="unknown_extension_slot",
        )
    handlers = ctx.bindings.chain(slot) if ctx.bindings is not None else []
    if not handlers:
        return value
    if is_fail_open(slot):
        return await _run_fail_open(ctx, slot, handlers, value)
    return await run_handlers(handlers, value, ctx=ctx)


async def _run_fail_open(
    ctx: Any,
    slot: str,
    handlers: Sequence[HandlerRef],
    value: Any,
) -> Any:
    """Reporting chains never take the Attempt down; the failure is recorded."""
    try:
        return await run_handlers(handlers, value, ctx=ctx)
    except Exception as exc:  # noqa: BLE001 — declared fail-open slot
        record = getattr(ctx, "record_fact", None)
        if callable(record):
            record(
                "slot_failed_open",
                {"slot": slot, "error": f"{type(exc).__name__}: {exc}"},
            )
        return value


__all__ = ["emit", "run_chain", "run_handlers"]
