"""Shared Attempt environment, agent service, and result-binding helpers.

Used by both ``ageval run`` and ``ageval results regrade`` so environment
option derivation, box specification, agent service startup, and verdict
mapping live in one place.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from typing import Any

from ageval.attempt.ctx import AttemptCtx
from ageval.config.model import LockedTaskConfig, thaw
from ageval.config.resources import resource_options
from ageval.environments.protocol import BoxSpec
from ageval.evaluation.bind import AttemptResult
from ageval.evidence.locators import default_runs_root
from ageval.evidence.store import AttemptEvidenceStore
from ageval.plugins.agent_binding import AgentBinder
from ageval.plugins.protocol import ExtensionGraph
from ageval.plugins.slots import ENVIRONMENT
from ageval.runtime.parent_agent import ParentAgentService, resolve_invoke_timeout_seconds
from ageval.runtime.rpc_transport import AgentServiceServer

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_ERROR = 2


def open_evidence(
    *,
    dataset_root: Path,
    lock: LockedTaskConfig,
    run_id: str,
    attempt_id: str,
) -> AttemptEvidenceStore:
    """Create the Attempt directory under ``.ageval/runs/`` and open its store."""
    del lock
    runs_root = default_runs_root(dataset_root)
    runs_root.mkdir(parents=True, exist_ok=True)
    return AttemptEvidenceStore(
        root=runs_root / attempt_id,
        attempt_id=attempt_id,
        run_id=run_id,
        dataset_root=dataset_root,
    )


def http_credentials_missing(lock: LockedTaskConfig) -> bool:
    """True when an HTTP executor needs a key and the locked base_url is not loopback."""
    from ageval.config.env_refs import resolve_locked_base_url
    from ageval.config.errors import ConfigError
    from ageval.plugins.executor_capabilities import get_capabilities
    from ageval.plugins.http_loopback import HTTP_EXECUTORS, http_key_present, is_http_loopback

    for row in lock.agent_profiles:
        executor = str(row.get("executor") or "").strip()
        if executor not in HTTP_EXECUTORS:
            continue
        raw = row.get("base_url")
        try:
            base = resolve_locked_base_url(raw if isinstance(raw, str) else None)
        except ConfigError:
            base = None
        if is_http_loopback(base):
            continue
        names: list[str] = []
        locator = row.get("api_key")
        if isinstance(locator, str) and locator.strip():
            names.append(locator.strip())
        caps = get_capabilities(executor)
        if caps is not None:
            for name in caps.credential_env_names:
                if name not in names:
                    names.append(name)
        if names and not http_key_present(names):
            return True
    return False


def executor_id(lock: LockedTaskConfig, profile_id: str) -> str:
    row = lock.profile_row(profile_id)
    if row is None:
        return ""
    executor = row.get("executor")
    return executor.strip() if isinstance(executor, str) else ""


def selected_profile_id(lock: LockedTaskConfig) -> str:
    """The role slot this Attempt runs, or "" for a task with no Agent at all.

    Extra roles open on demand, per session.
    """
    rows = list(lock.agent_profiles)
    if not rows:
        return ""
    active = thaw(lock.parameters).get("active_profile")
    if isinstance(active, str) and active.strip():
        return active.strip()
    return str(rows[0].get("id"))


def environment_options(lock: LockedTaskConfig) -> dict[str, Any]:
    """Job options the box kind reads (never the executor's own options)."""
    overlay = thaw(lock.job_overlay) if lock.job_overlay is not None else {}
    options = overlay.get("environment_options")
    return dict(options) if isinstance(options, dict) else {}


def agent_environment_options(lock: LockedTaskConfig, graph: ExtensionGraph) -> dict[str, Any]:
    """Winner options plus derived egress allowlist (hostnames only)."""
    winner = graph.winners.get(ENVIRONMENT)
    options = dict(winner.options or {}) if winner is not None else environment_options(lock)
    if str(options.get("egress") or "") == "llm":
        options["egress_allowlist"] = egress_allowlist(lock)
        compose_mcp = mcp_compose_hosts(lock)
        if compose_mcp:
            options["egress_mcp_compose_hosts"] = compose_mcp
    if lock.environment == "docker":
        options.update(resource_options(thaw(lock.parameters), scoring=False))
    merge_attempt_declarations(options, thaw(lock.parameters))
    return options


def merge_attempt_declarations(
    options: MutableMapping[str, Any], parameters: Mapping[str, Any]
) -> None:
    """Copy task network, caps, and main env onto the agent box options.

    A key already set on the job ``environment_options`` wins. ``options`` is
    the in-memory start dict. It is not written back onto the lock.
    """
    mode = parameters.get("network_mode")
    if "network_mode" not in options and isinstance(mode, str) and mode.strip():
        options["network_mode"] = mode.strip()
    caps = parameters.get("cap_add")
    if "cap_add" not in options and isinstance(caps, str) and caps.strip():
        options["cap_add"] = [caps.strip()]
    elif "cap_add" not in options and isinstance(caps, list | tuple) and caps:
        options["cap_add"] = list(caps)
    env = parameters.get("main_environment")
    if "main_environment" not in options and isinstance(env, dict) and env:
        options["main_environment"] = dict(env)
    elif "main_environment" not in options and isinstance(env, list | tuple) and env:
        options["main_environment"] = list(env)
    if parameters.get("package_layout") == "harbor":
        apply_harbor_box_options(options, parameters)


def apply_harbor_box_options(
    options: MutableMapping[str, Any], parameters: Mapping[str, Any]
) -> None:
    """Harbor policy knobs the docker kind already understands. Job options win."""
    if parameters.get("harbor_network") == "no-network" and "network" not in options:
        options["network"] = "none"
    user = parameters.get("harbor_user")
    if "user" not in options and isinstance(user, str) and user.strip():
        options["user"] = user.strip()
    image = parameters.get("docker_image")
    if "docker_image" not in options and isinstance(image, str) and image.strip():
        options["docker_image"] = image.strip()
    if parameters.get("align_app") is True:
        options["align_app"] = True
    if parameters.get("drop_compose_main") is True:
        options["drop_compose_main"] = True
    workdir = parameters.get("harbor_workdir")
    if (
        "workdir" not in options
        and isinstance(workdir, str)
        and workdir.strip()
        and workdir.strip() != "/app"
    ):
        options["workdir"] = workdir.strip()
    env = options.get("main_environment")
    if isinstance(env, dict) and env:
        from ageval.harbor.layout import expand_harbor_env

        options["main_environment"] = expand_harbor_env({str(k): str(v) for k, v in env.items()})


def mcp_compose_hosts(lock: LockedTaskConfig) -> list[str]:
    """Compose-internal MCP service hostnames exempt from ``egress: llm`` proxy."""
    from urllib.parse import urlsplit

    from ageval.config.validate_mcp import is_compose_internal_host

    hosts: list[str] = []
    for row in getattr(lock, "mcp_servers", ()) or ():
        if str(row.get("transport") or "").lower() not in {"http", "sse"}:
            continue
        url = row.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        host = (urlsplit(url.strip()).hostname or "").strip().lower().rstrip(".")
        if host and is_compose_internal_host(host):
            hosts.append(host)
    return sorted(set(hosts))


def egress_allowlist(lock: LockedTaskConfig) -> list[str]:
    from urllib.parse import urlparse

    from ageval.config.env_refs import resolve_locked_base_url
    from ageval.config.errors import ConfigError
    from ageval.config.profiles import authored_egress_hosts

    hosts: list[str] = []
    for row in lock.agent_profiles:
        raw = row.get("base_url")
        try:
            url = resolve_locked_base_url(raw if isinstance(raw, str) else None)
        except ConfigError:
            continue
        if not url:
            continue
        host = urlparse(str(url)).hostname
        if host:
            hosts.append(host)
    hosts.extend(authored_egress_hosts(environment_options(lock)))
    return sorted(set(hosts))


def box_spec(
    lock: LockedTaskConfig,
    *,
    task_root: Path,
    attempt_root: Path,
) -> BoxSpec:
    """Engine context for the box: the work root plus whatever recipe shipped."""
    references = thaw(lock.resolved_references)
    context = references.get("environment_build_context")
    return BoxSpec(
        attempt_root=attempt_root,
        task_root=task_root,
        repo_root=Path.cwd(),
        dockerfile=references.get("environment_dockerfile"),
        compose_file=references.get("environment_compose"),
        build_context=context if isinstance(context, str) and context.strip() else None,
    )


def bind_evaluate_session_target(ctx: AttemptCtx, agent_service: AgentServiceServer) -> None:
    """Let evaluate-phase session(environment=) rebind ACP onto a named host."""
    parent = getattr(agent_service, "service", None)
    if parent is None:
        return
    from ageval.attempt.phases.evaluate import bind_named_environment, named_evaluate_environments

    names = frozenset(named_evaluate_environments(ctx))
    parent.evaluate_environment_names = names if names else None
    if not names:
        return
    parent.evaluate_environment_binder = lambda name, profile_id=None: bind_named_environment(
        ctx, name, profile_id=profile_id
    )


def start_agent_service(
    *,
    attempt_id: str,
    binder: AgentBinder,
    lock: LockedTaskConfig,
    evidence: AttemptEvidenceStore,
) -> AgentServiceServer:
    """Start the parent Agent Service the worker will call back into."""
    limits = thaw(lock.limits)
    parameters = thaw(lock.parameters)
    service = ParentAgentService(
        attempt_id=attempt_id,
        binder=binder,
        agent_invocation_limit=int(limits["agent_invocations"]),
        agent_concurrency=int(limits["agent_concurrency"]),
        evidence_store=evidence,
        invoke_timeout_seconds=resolve_invoke_timeout_seconds(parameters),
    )
    # Short path: a Unix socket name has ~100 usable bytes, evidence roots do not.
    socket_dir = Path(tempfile.mkdtemp(prefix="ageval-"))
    server = AgentServiceServer(service, socket_dir / "agent.sock")
    server.start()
    return server


def optional_dir(task_root: Path, lock: LockedTaskConfig, ref: str, fallback: str) -> Path | None:
    refs = thaw(lock.resolved_references)
    rel = refs.get(ref) or fallback
    candidate = task_root / str(rel)
    return candidate if candidate.is_dir() else None


def error_fact(ctx: AttemptCtx) -> dict[str, object] | None:
    """The phase_failed object, or None when the Attempt was judged."""
    for fact in reversed(ctx.phase_facts):
        if fact.name != "phase_failed":
            continue
        detail = fact.detail
        title = detail.get("title")
        if not isinstance(title, str) or not title:
            return None
        phase = detail.get("phase")
        message = detail.get("message")
        return {
            "phase": phase if isinstance(phase, str) else None,
            "title": title,
            "message": message if isinstance(message, str) else "",
        }
    return None


def fact_detail(ctx: AttemptCtx, name: str, key: str) -> str | None:
    """Last recorded value of one fact detail, for the result document."""
    for fact in reversed(ctx.phase_facts):
        if fact.name == name:
            value = fact.detail.get(key)
            return str(value) if value else None
    return None


def write_result(evidence: AttemptEvidenceStore, result: AttemptResult) -> None:
    from ageval.evidence.attempt_record import write_attempt_result

    write_attempt_result(evidence.root, result.as_dict())


def exit_code(result: AttemptResult) -> int:
    if result.status == "PASS":
        return EXIT_PASS
    if result.status == "FAIL":
        return EXIT_FAIL
    return EXIT_ERROR
