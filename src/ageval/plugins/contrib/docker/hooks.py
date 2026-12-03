"""Docker chain handlers.

``after_environment`` is where ``egress: llm`` becomes a boundary: trusted setup
has already run on the ordinary bridge, and the runtime handle is not published
yet. This slot fails its phase, unlike ``before_run``, which is fail-open and
would let a solver start on a network that still routes around the proxy.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, cast

from ageval.plugins.protocol import NextFn


async def cut_over_egress(ctx: Any, value: Any, nxt: NextFn) -> Any:
    """Apply the environment's own egress restriction, if it declares one."""
    cut = getattr(ctx.host, "cut_over_egress", None)
    if callable(cut):
        await cast(Callable[[], Awaitable[object]], cut)()
        _record_boundary(ctx)
    return await nxt(value)


def _record_boundary(ctx: Any) -> None:
    """Names only: the allowlist and proxy address are not secrets, ids are enough."""
    handle_fn = getattr(ctx.host, "runtime_handle", None)
    handle = handle_fn() if callable(handle_fn) else {}
    if not isinstance(handle, dict) or not handle.get("egress_network"):
        return
    ctx.record_fact(
        "egress_cut_over",
        {
            "network": handle["egress_network"],
            "proxy_container": handle.get("egress_proxy_container"),
        },
    )


__all__ = ["cut_over_egress"]
