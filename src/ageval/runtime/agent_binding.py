"""Agent binding contracts and model-argument helpers.

Concrete plugin-backed binding (``AgentBinder``) lives in
``ageval.plugins.agent_binding``. Runtime depends only on these contracts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from ageval.runtime.chains import ChainGraph


class UnknownProfileError(LookupError):
    """The task asked for a profile the job never declared."""


@dataclass(frozen=True, slots=True)
class BoundAgent:
    """One executor instance plus the graph its chain slots come from."""

    profile_id: str
    plugin_id: str
    executor: Any
    graph: ChainGraph
    model: str


@runtime_checkable
class AgentBinderProtocol(Protocol):
    """Read-only binding contract consumed by ``ParentAgentService``."""

    def profile(self, profile_id: str) -> Mapping[str, Any]: ...

    def graph(self, profile_id: str) -> ChainGraph: ...

    def bind(self, profile_id: str) -> BoundAgent: ...

    def stall_budget_raw(self, row: Mapping[str, Any], options: Mapping[str, Any]) -> Any: ...


def executor_model_argument(raw: Any) -> str | dict[str, Any]:
    """Value passed to the executor factory. A missing model stays ``entry-default``."""
    from ageval.config.profiles import model_argument

    parsed = model_argument(raw)
    if parsed is None:
        return "entry-default"
    return parsed


def executor_model_id(raw: Any) -> str:
    """String id recorded on the session. Nested models use ``model.id``."""
    from ageval.config.profiles import model_id

    return model_id(raw) or "entry-default"


def text_or_none(raw: Any) -> str | None:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None
