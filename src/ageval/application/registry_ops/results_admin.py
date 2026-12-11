"""Result governance, visibility, deletion, and inbox workflow operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ageval.application.registry_ops.results_inspect import ItemsListResult, require_result_kind
from ageval.config.errors import ConfigError
from ageval.registry.client import RegistryError

ClientFactory = Callable[..., Any]


def attach_suite_agent(
    client_factory: ClientFactory,
    *,
    suite_run_id: str,
    agent: str,
    role: str | None = None,
    registry_url: str | None = None,
) -> dict[str, Any]:
    """Attach a published ``org/name@version`` onto a Registry suite overlay."""
    sid = suite_run_id.strip()
    spec = agent.strip()
    if not sid:
        raise ConfigError("invalid_request", "suite-run is required", location="--suite-run")
    if not spec:
        raise ConfigError("invalid_request", "agent is required", location="--agent")
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        payload = client.attach_suite_agent(
            suite_run_id=sid,
            agent=spec,
            role=role.strip() if isinstance(role, str) and role.strip() else None,
        )
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, **payload}


def apply_request(
    client_factory: ClientFactory,
    *,
    kind: str,
    suite_run_id: str,
    agent: str | None = None,
    registry_url: str | None = None,
) -> dict[str, Any]:
    kind_s = kind.strip()
    sid = suite_run_id.strip()
    if kind_s not in {"leaderboard_list", "agent_performance"}:
        raise ConfigError("invalid_request", "unknown request kind", location="--kind")
    if not sid:
        raise ConfigError("invalid_request", "suite-run is required", location="--suite-run")
    if kind_s == "agent_performance" and not (agent or "").strip():
        raise ConfigError("invalid_request", "agent is required", location="--agent")
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        payload = client.apply_request(
            kind=kind_s,
            suite_run_id=sid,
            agent=agent.strip() if isinstance(agent, str) and agent.strip() else None,
        )
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, **payload}


def list_inbox(
    client_factory: ClientFactory,
    *,
    registry_url: str | None = None,
) -> ItemsListResult:
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        items = client.list_inbox()
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, "items": items, "count": len(items)}


def decide_requests(
    client_factory: ClientFactory,
    *,
    ids: list[str],
    action: str,
    registry_url: str | None = None,
) -> dict[str, Any]:
    action_s = action.strip()
    if action_s not in {"approve", "reject"}:
        raise ConfigError(
            "invalid_request", "action must be approve or reject", location="--action"
        )
    want = [i.strip() for i in ids if i.strip()]
    if not want:
        raise ConfigError("invalid_request", "id is required", location="--id")
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        payload = client.decide_requests(ids=want, action=action_s)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, **payload}


def delete_result(
    client_factory: ClientFactory,
    *,
    result_kind: str,
    result_id: str,
    with_attempts: bool = False,
    registry_url: str | None = None,
) -> dict[str, Any]:
    """Delete an attempt or suite result owned by the current principal."""
    require_result_kind(result_kind)
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        if result_kind == "attempt":
            if with_attempts:
                raise ConfigError(
                    "invalid_request",
                    "--with-attempts is only valid for suite results",
                    location="registry",
                )
            return client.delete_attempt(result_id)
        return client.delete_suite(result_id, with_attempts=with_attempts)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc


def set_result_visibility(
    client_factory: ClientFactory,
    *,
    result_kind: str,
    result_id: str,
    visibility: str,
    registry_url: str | None = None,
) -> dict[str, Any]:
    """Set attempt/suite visibility after create (owner only)."""
    require_result_kind(result_kind)
    if visibility not in {"public", "private"}:
        raise ConfigError(
            "invalid_request",
            "visibility must be public or private",
            location="registry",
        )
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        if result_kind == "attempt":
            return client.set_attempt_visibility(result_id, visibility=visibility)
        return client.set_suite_visibility(result_id, visibility=visibility)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
