"""Profile id → a live Agent backend for this Attempt.

The task asks for a session by profile name and gets nothing else: the graph
that names the winning executor was fixed at lock time, and the box it attaches
to is the one this Attempt already opened. Nothing is re-resolved per invoke.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ageval.config.env_refs import resolve_locked_base_url
from ageval.plugins.binding import bind_winner
from ageval.plugins.options import stall_budget_raw as plugin_stall_budget_raw
from ageval.plugins.protocol import ExtensionGraph, intent_from_profile
from ageval.plugins.registry import ExtensionRegistry
from ageval.plugins.resolve import resolve
from ageval.plugins.services import ServiceTable
from ageval.plugins.slots import ENVIRONMENT, EXECUTOR
from ageval.runtime.agent_binding import (
    BoundAgent,
    UnknownProfileError,
    executor_model_argument,
    executor_model_id,
    text_or_none,
)


@dataclass
class AgentBinder:
    """Binds declared profiles to executors against one open box."""

    profiles: tuple[Mapping[str, Any], ...]
    services: ServiceTable
    registry: ExtensionRegistry
    environment: str | None = None
    environment_options: Mapping[str, Any] = field(default_factory=dict)
    requires: Mapping[str, Sequence[str]] = field(default_factory=dict)
    task_root: Path | None = None
    _graphs: dict[str, ExtensionGraph] = field(default_factory=dict, repr=False)

    def profile(self, profile_id: str) -> Mapping[str, Any]:
        for row in self.profiles:
            if str(row.get("id") or "") == profile_id:
                return row
        raise UnknownProfileError(profile_id)

    def graph(self, profile_id: str) -> ExtensionGraph:
        """Resolved graph for *profile_id* (one resolve per profile per Attempt).

        The empty id is the Attempt of a task that declares no role slot: it
        still needs a box, it just never opens a session.
        """
        found = self._graphs.get(profile_id)
        if found is not None:
            return found
        row = self.profile(profile_id) if profile_id else {}
        intent = intent_from_profile(
            row,
            environment=self.environment,
            environment_options=self.environment_options,
            requires=self.requires,
        )
        intent.profile_id = profile_id
        graph = resolve(intent, self.registry)
        self._graphs[profile_id] = graph
        return graph

    def bind(self, profile_id: str) -> BoundAgent:
        """Construct the executor for *profile_id* against the open box."""
        row = self.profile(profile_id)
        graph = self.graph(profile_id)
        winner = graph.winners[EXECUTOR]
        host = self.services.require(ENVIRONMENT)
        placement = host.placement()
        package_root = str(self.task_root) if self.task_root is not None else None

        raw_model = row.get("model")
        mcp_proxy = self.services.get("mcp_proxy")
        mcp_servers: list[dict[str, object]] = []
        if mcp_proxy is not None and callable(getattr(mcp_proxy, "acp_server_descriptors", None)):
            raw_descs = mcp_proxy.acp_server_descriptors()
            if isinstance(raw_descs, list):
                mcp_servers = raw_descs
        executor = bind_winner(
            self.registry,
            graph,
            EXECUTOR,
            profile_id=profile_id,
            model=executor_model_argument(raw_model),
            base_url=resolve_locked_base_url(text_or_none(row.get("base_url"))),
            api_key=text_or_none(row.get("api_key")),
            host=host,
            placement=placement,
            package_root=package_root,
            mcp_servers=mcp_servers,
        )
        return BoundAgent(
            profile_id=profile_id,
            plugin_id=winner.plugin_id,
            executor=executor,
            graph=graph,
            model=executor_model_id(raw_model),
        )

    def stall_budget_raw(self, row: Mapping[str, Any], options: Mapping[str, Any]) -> Any:
        """Resolve the raw upstream stall budget for one profile via its plugin Options."""
        return plugin_stall_budget_raw(self, row, options)
