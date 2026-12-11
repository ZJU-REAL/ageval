"""Onion-middleware chain execution and minimal graph protocol.

Shared by runtime (Agent Service session hooks) and Attempt phases without
coupling runtime to plugins or Attempt.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable

NextFn = Callable[[Any], Awaitable[Any]]


@runtime_checkable
class HandlerRefLike(Protocol):
    """Minimal handler reference exposed by resolved extension graphs."""

    @property
    def handler(self) -> Callable[..., Any]: ...


@runtime_checkable
class ChainGraph(Protocol):
    """Minimal read-only graph surface needed to run chain slots."""

    @property
    def chains(self) -> Any: ...

    def chain(self, slot: str) -> Sequence[HandlerRefLike]: ...


async def run_chain(graph: ChainGraph | None, slot: str, value: Any, *, ctx: Any = None) -> Any:
    """Run one chain slot from an already-resolved graph."""
    handlers = graph.chain(slot) if graph is not None else ()
    return await run_handlers(handlers, value, ctx=ctx)


async def run_handlers(
    handlers: Sequence[HandlerRefLike],
    value: Any,
    *,
    ctx: Any = None,
) -> Any:
    """Execute an ordered handler list as onion middleware."""
    if not handlers:
        return value

    async def _tail(v: Any) -> Any:
        return v

    next_fn: NextFn = _tail
    for href in reversed(list(handlers)):
        next_fn = _wrap(href, next_fn, ctx=ctx)
    return await next_fn(value)


def _wrap(href: HandlerRefLike, nxt: NextFn, *, ctx: Any) -> NextFn:
    handler = href.handler

    async def _call(value: Any) -> Any:
        result = handler(ctx, value, nxt)
        if hasattr(result, "__await__"):
            return await result
        return result

    return _call
