"""Harbor ``task.toml`` synthesis into an ``ageval.task/1`` document + ref overlay."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ageval.config.constants import DEFAULTS
from ageval.config.errors import (
    ERROR_HARBOR_NETWORK,
    ERROR_HARBOR_UNSUPPORTED,
    ERROR_INVALID_PACKAGE,
    ERROR_INVALID_SCHEMA,
    ERROR_MISSING_REFERENCE,
    ERROR_UNKNOWN_TASK,
    ConfigError,
)
from ageval.harbor.layout import (
    EVAL_ENTRYPOINT,
    HARBOR_ROLE,
    LAYOUT_HARBOR,
    REWARD_JSON,
    REWARD_TEXT,
    RUN_ENTRYPOINT,
    SCORING_ENV,
    TEST_SCRIPT,
    reject_converted_member,
    reject_unknown_top_level,
    require_task_files,
)

_ROOT_KEYS = frozenset(
    {
        "schema_version",
        "version",
        "task",
        "metadata",
        "verifier",
        "agent",
        "environment",
        "solution",
        "source",
        "artifacts",
    }
)
_ENV_KEYS = frozenset(
    {
        "build_timeout_sec",
        "docker_image",
        "os",
        "cpus",
        "memory_mb",
        "memory",
        "storage_mb",
        "storage",
        "gpus",
        "gpu_types",
        "tpu",
        "mcp_servers",
        "env",
        "skills_dir",
        "healthcheck",
        "workdir",
        "user",
        "allow_internet",
        "network_mode",
        "allowed_hosts",
    }
)
_AGENT_KEYS = frozenset({"timeout_sec", "user", "network_mode", "allowed_hosts"})
_VERIFIER_KEYS = frozenset(
    {
        "timeout_sec",
        "env",
        "user",
        "environment_mode",
        "environment",
        "collect",
        "network_mode",
        "allowed_hosts",
    }
)
_TASK_KEYS = frozenset({"name", "authors"})
_COMPOSE_NAMES = ("compose.yaml", "docker-compose.yaml")
_SIZE_RE = re.compile(r"^([0-9]*\.?[0-9]+)\s*([KMG])$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class HarborSpec:
    """Mapped task plus the lock-reference overlay the ageval allowlist cannot express."""

    document: dict[str, object]
    refs: dict[str, object]


def load_harbor_spec(task_dir: Path, task_id: str) -> HarborSpec:
    """Read ``task.toml`` and return the synthetic task document plus ref overlay."""
    root = task_dir.expanduser().resolve(strict=False)
    if root.name != task_id:
        raise ConfigError(
            ERROR_UNKNOWN_TASK,
            f"task_id mismatch: directory={root.name!r} cli={task_id!r}",
            location="/task_id",
        )
    reject_converted_member(root)
    require_task_files(root)
    reject_unknown_top_level(root)
    raw = _read_toml(root / "task.toml")
    return _spec_from_toml(raw, task_id=task_id, root=root)


def _read_toml(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"cannot read task.toml: {exc}",
            location="task.toml",
        ) from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"invalid task.toml: {exc}",
            location="task.toml",
        ) from exc
    if not isinstance(data, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "task.toml root must be a table", location="task.toml"
        )
    return data


def _spec_from_toml(raw: dict[str, object], *, task_id: str, root: Path) -> HarborSpec:
    if "steps" in raw:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            "multi-step [[steps]] tasks are not supported",
            location="steps",
        )
    unknown = sorted(set(raw) - _ROOT_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported task.toml keys: {unknown}",
            location="task.toml",
        )
    _check_task_name(raw.get("task"), task_id)
    gaps: list[str] = []
    parameters: dict[str, object] = {
        "package_layout": LAYOUT_HARBOR,
        "align_app": True,
        "drop_compose_main": True,
        "harbor_test_script": TEST_SCRIPT,
        "harbor_reward_json": REWARD_JSON,
        "harbor_reward_text": REWARD_TEXT,
        "harbor_scoring_env": SCORING_ENV,
        "harbor_oracle": False,
    }
    limits: dict[str, object] = {}
    mcp_servers: list[dict[str, object]] = []
    env = _table(raw.get("environment"), "environment")
    _map_environment(env, parameters=parameters, limits=limits, gaps=gaps, mcp_servers=mcp_servers)
    agent = _table(raw.get("agent"), "agent")
    _map_agent(agent, limits=limits, parameters=parameters)
    verifier = _table(raw.get("verifier"), "verifier")
    evaluation, uploads, verifier_image = _map_verifier(
        verifier, root=root, parameters=parameters, limits=limits, gaps=gaps
    )
    attach_collect(evaluation, raw, gaps=gaps)
    _map_solution(raw.get("solution"), gaps=gaps)
    _require_image_or_environment(root, parameters)
    if (
        not parameters.get("docker_image")
        and not (root / "environment" / "Dockerfile").is_file()
        and _compose_rel(root) is not None
    ):
        gaps.append("compose_main_is_not_the_attempt_image")
    if gaps:
        parameters["harbor_known_gaps"] = gaps

    default_limits = DEFAULTS["limits"]
    merged_limits: dict[str, object] = (
        {**default_limits, **limits} if isinstance(default_limits, dict) else dict(limits)
    )
    document: dict[str, object] = {
        "format": "ageval.task/1",
        "task_id": task_id,
        "agent_profiles": [{"id": HARBOR_ROLE}],
        "parameters": parameters,
        "limits": merged_limits,
        "artifacts": {"publishable": []},
        "evaluation": evaluation,
        "requires": {},
    }
    if mcp_servers:
        document["mcp_servers"] = mcp_servers
    refs = _ref_overlay(
        root,
        parameters=parameters,
        uploads=uploads,
        verifier_image=verifier_image,
    )
    return HarborSpec(document=document, refs=refs)


def _table(value: object, location: str) -> dict[str, object]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, f"{location} must be a table", location=location)
    return value


def _check_task_name(task: object, task_id: str) -> None:
    if task is None:
        return
    if not isinstance(task, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "[task] must be a table", location="task")
    unknown = sorted(set(task) - _TASK_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [task] keys: {unknown}",
            location="task",
        )
    name = task.get("name")
    if name is None:
        return
    if not isinstance(name, str) or name != task_id:
        raise ConfigError(
            ERROR_UNKNOWN_TASK,
            f"[task].name {name!r} must match the directory name {task_id!r}",
            location="task.name",
        )


def _map_environment(
    env: dict[str, object],
    *,
    parameters: dict[str, object],
    limits: dict[str, object],
    gaps: list[str],
    mcp_servers: list[dict[str, object]],
) -> None:
    unknown = sorted(set(env) - _ENV_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [environment] keys: {unknown}",
            location="environment",
        )
    if "build_timeout_sec" in env:
        limits["environment_seconds"] = _positive_seconds(
            env.get("build_timeout_sec"), "environment.build_timeout_sec"
        )
        gaps.append("build_timeout_sec_bounds_the_environment_phase")
    os_name = env.get("os", "linux")
    if not isinstance(os_name, str) or os_name.strip().lower() != "linux":
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            "only environment.os = linux is supported",
            location="environment.os",
        )
    if env.get("tpu") is not None:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            "TPU environments are not supported",
            location="environment.tpu",
        )
    servers = env.get("mcp_servers")
    if servers is not None:
        mcp_servers.extend(_map_mcp_servers(servers))
    if env.get("healthcheck") is not None:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            "healthchecks are not supported",
            location="environment.healthcheck",
        )
    if env.get("skills_dir"):
        gaps.append("skills_dir")
    if "storage_mb" in env or "storage" in env:
        gaps.append("storage_mb")
    image = env.get("docker_image")
    if image is not None:
        if not isinstance(image, str) or not image.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "environment.docker_image must be a non-empty string",
                location="environment.docker_image",
            )
        parameters["docker_image"] = image.strip()
    _copy_resources(env, parameters, prefix="")
    _map_network(env, parameters, location="environment")
    _map_user(env.get("user"), parameters, key="harbor_user", location="environment.user")
    workdir = env.get("workdir")
    if workdir is not None:
        if not isinstance(workdir, str) or not workdir.startswith("/"):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "environment.workdir must be an absolute path",
                location="environment.workdir",
            )
        parameters["harbor_workdir"] = workdir
    mapped_env = _string_map(env.get("env"), location="environment.env")
    if mapped_env:
        parameters["main_environment"] = mapped_env


_HARBOR_MCP_KEYS = frozenset(
    {
        "name",
        "transport",
        "url",
        "command",
        "args",
        "env",
        "headers",
        "version",
        "digest",
        "resettable",
        "direct",
    }
)


def _map_mcp_servers(raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "environment.mcp_servers must be an array of tables",
            location="environment.mcp_servers",
        )
    mapped: list[dict[str, object]] = []
    for idx, item in enumerate(raw):
        loc = f"environment.mcp_servers[{idx}]"
        if not isinstance(item, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "environment.mcp_servers entry must be a table",
                location=loc,
            )
        unknown = sorted(set(item) - _HARBOR_MCP_KEYS)
        if unknown:
            raise ConfigError(
                ERROR_HARBOR_UNSUPPORTED,
                f"unsupported environment.mcp_servers keys: {unknown}",
                location=loc,
            )
        row = dict(item)
        transport = row.get("transport")
        if isinstance(transport, str) and transport.strip().lower() == "streamable-http":
            row["transport"] = "http"
        mapped.append(row)
    return mapped


def _map_agent(
    agent: dict[str, object],
    *,
    limits: dict[str, object],
    parameters: dict[str, object],
) -> None:
    unknown = sorted(set(agent) - _AGENT_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [agent] keys: {unknown}",
            location="agent",
        )
    _reject_phase_network(agent, location="agent")
    # Absent agent.timeout_sec must not inherit verifier.timeout_sec.
    if "timeout_sec" in agent:
        limits["wall_time_seconds"] = _positive_seconds(
            agent.get("timeout_sec"), "agent.timeout_sec"
        )
    _map_user(agent.get("user"), parameters, key="harbor_user", location="agent.user")


def _map_verifier(
    verifier: dict[str, object],
    *,
    root: Path,
    parameters: dict[str, object],
    limits: dict[str, object],
    gaps: list[str],
) -> tuple[dict[str, object], list[dict[str, str]], dict[str, str] | None]:
    unknown = sorted(set(verifier) - _VERIFIER_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [verifier] keys: {unknown}",
            location="verifier",
        )
    _reject_phase_network(verifier, location="verifier")
    if "timeout_sec" in verifier:
        limits["evaluate_seconds"] = _positive_seconds(
            verifier.get("timeout_sec"), "verifier.timeout_sec"
        )
    _map_user(
        verifier.get("user"),
        parameters,
        key="harbor_verifier_user",
        location="verifier.user",
    )
    nested = verifier.get("environment")
    if isinstance(nested, dict):
        gpus = nested.get("gpus")
        if isinstance(gpus, int) and not isinstance(gpus, bool) and gpus > 0:
            parameters["verifier_gpus"] = gpus
    docker_image = parameters.get("docker_image")
    mode, image, preinstalled = _verifier_image(
        verifier,
        root=root,
        gaps=gaps,
        agent_image=docker_image if isinstance(docker_image, str) else None,
    )
    parameters["harbor_verifier_mode"] = mode
    evaluation: dict[str, object] = {}
    if image is not None:
        evaluation["environments"] = {SCORING_ENV: image}
    uploads = [] if preinstalled else [{"source": "tests", "dest": "/tests"}]
    return evaluation, uploads, image


def _verifier_image(
    verifier: dict[str, object],
    *,
    root: Path,
    gaps: list[str],
    agent_image: str | None,
) -> tuple[str, dict[str, str] | None, bool]:
    """Return ``(mode, named image recipe or None, tests preinstalled)``.

    ``tests/Dockerfile`` is a separate verifier image and already contains
    ``/tests/test.sh``. An explicit ``environment_mode = separate`` never falls
    back to the agent container.
    """
    nested = verifier.get("environment")
    if nested is not None and not isinstance(nested, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "verifier.environment must be a table",
            location="verifier.environment",
        )
    mode_raw = verifier.get("environment_mode")
    if mode_raw is not None and mode_raw not in {"shared", "separate"}:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "verifier.environment_mode must be shared or separate",
            location="verifier.environment_mode",
        )
    if mode_raw == "shared" and nested:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "verifier.environment_mode shared cannot set verifier.environment",
            location="verifier.environment_mode",
        )
    tests_dockerfile = (root / "tests" / "Dockerfile").is_file()
    if nested:
        recipe = _environment_recipe(nested, root=root, location="verifier.environment", gaps=gaps)
        preinstalled = recipe.get("dockerfile") == "tests/Dockerfile"
        return "separate", recipe, preinstalled
    if mode_raw == "shared":
        return "shared", None, False
    if tests_dockerfile:
        return "separate", {"dockerfile": "tests/Dockerfile", "context": "tests"}, True
    if mode_raw == "separate":
        recipe = _clone_agent_environment(root, agent_image)
        return "separate", recipe, False
    return "shared", None, False


def _environment_recipe(
    env: dict[str, object],
    *,
    root: Path,
    location: str,
    gaps: list[str],
) -> dict[str, str]:
    unknown = sorted(set(env) - _ENV_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [{location}] keys: {unknown}",
            location=location,
        )
    if env.get("cpus") is not None or env.get("memory_mb") is not None or env.get("memory"):
        gaps.append("verifier_cpu_memory")
    if "storage_mb" in env or "storage" in env:
        gaps.append("verifier_storage_mb")
    image = env.get("docker_image")
    if isinstance(image, str) and image.strip():
        return {"docker_image": image.strip()}
    if (root / "tests" / "Dockerfile").is_file() and location.startswith("verifier"):
        return {"dockerfile": "tests/Dockerfile", "context": "tests"}
    if (root / "environment" / "Dockerfile").is_file():
        return {"dockerfile": "environment/Dockerfile", "context": "environment"}
    raise ConfigError(
        ERROR_MISSING_REFERENCE,
        f"{location} needs docker_image or a Dockerfile",
        location=location,
    )


def _clone_agent_environment(root: Path, agent_image: str | None) -> dict[str, str]:
    if agent_image:
        return {"docker_image": agent_image}
    if (root / "environment" / "Dockerfile").is_file():
        return {"dockerfile": "environment/Dockerfile", "context": "environment"}
    raise ConfigError(
        ERROR_MISSING_REFERENCE,
        "verifier.environment_mode separate needs tests/Dockerfile, "
        "[verifier.environment], or environment/Dockerfile",
        location="verifier.environment_mode",
    )


def _map_solution(solution: object, *, gaps: list[str]) -> None:
    if solution is None:
        return
    if not isinstance(solution, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "solution must be a table", location="solution")
    unknown = sorted(set(solution) - {"env"})
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported [solution] keys: {unknown}",
            location="solution",
        )
    if solution.get("env"):
        gaps.append("solution.env")


def _require_image_or_environment(root: Path, parameters: dict[str, object]) -> None:
    has_image = bool(parameters.get("docker_image"))
    has_env = (root / "environment").is_dir()
    if not has_image and not has_env:
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            "Harbor task needs environment/ or environment.docker_image",
            location="environment",
        )
    if has_env and not has_image and not (root / "environment" / "Dockerfile").is_file():
        compose = any((root / "environment" / name).is_file() for name in _COMPOSE_NAMES)
        if not compose:
            raise ConfigError(
                ERROR_MISSING_REFERENCE,
                "environment/ needs a Dockerfile or a compose file when docker_image is unset",
                location="environment/Dockerfile",
            )


def _ref_overlay(
    root: Path,
    *,
    parameters: dict[str, object],
    uploads: list[dict[str, str]],
    verifier_image: dict[str, str] | None,
) -> dict[str, object]:
    refs: dict[str, object] = {
        "run_entrypoint": RUN_ENTRYPOINT,
        "run_module_file": "ageval.harbor.run",
        "evaluation_entrypoint": EVAL_ENTRYPOINT,
        "evaluation_module_file": "ageval.harbor.evaluate",
    }
    if uploads:
        refs["package_uploads"] = uploads
    if not parameters.get("docker_image") and (root / "environment" / "Dockerfile").is_file():
        refs["environment_build_context"] = "environment"
        refs["environment_dockerfile"] = "environment/Dockerfile"
    compose = _compose_rel(root)
    if compose is not None:
        refs["environment_compose"] = compose
    if verifier_image and verifier_image.get("context"):
        refs["evaluation_build_context"] = verifier_image["context"]
    return refs


def _compose_rel(root: Path) -> str | None:
    env = root / "environment"
    if (env / "compose.yaml").is_file():
        return "environment/compose.yaml"
    if (env / "docker-compose.yaml").is_file():
        return "environment/docker-compose.yaml"
    return None


def attach_collect(
    evaluation: dict[str, object],
    raw: dict[str, object],
    *,
    gaps: list[str],
) -> None:
    """Fill ``evaluation.collect``: commands first, then artifact paths."""
    verifier = _table(raw.get("verifier"), "verifier")
    rows = _collect_rows(verifier.get("collect"), raw.get("artifacts"), gaps=gaps)
    if rows:
        evaluation["collect"] = rows


def _collect_rows(
    commands: object,
    raw_artifacts: object,
    *,
    gaps: list[str],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    if commands is not None:
        if not isinstance(commands, list):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "verifier.collect must be an array",
                location="verifier.collect",
            )
        for index, item in enumerate(commands):
            rows.append(_one_command(item, f"verifier.collect[{index}]", gaps=gaps))
    if raw_artifacts is not None:
        if not isinstance(raw_artifacts, list):
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "artifacts must be an array", location="artifacts"
            )
        for index, item in enumerate(raw_artifacts):
            rows.append(_one_artifact(item, f"artifacts[{index}]", gaps=gaps))
    return rows


def _one_command(item: object, location: str, *, gaps: list[str]) -> dict[str, object]:
    if not isinstance(item, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "collect entry must be a table", location=location)
    unknown = sorted(set(item) - {"command", "service", "timeout_sec", "user"})
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported collect keys: {unknown}",
            location=location,
        )
    command = item.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "collect command must be a non-empty string", location=location
        )
    row: dict[str, object] = {"command": command}
    service = _optional_service(item.get("service"), location)
    if service is not None and service != "main":
        row["service"] = service
    if "timeout_sec" in item:
        row["timeout_sec"] = _positive_seconds(item.get("timeout_sec"), f"{location}.timeout_sec")
    if item.get("user") is not None:
        _uid_only(item.get("user"), f"{location}.user")
        gaps.append("verifier.collect.user")
    return row


def _one_artifact(item: object, location: str, *, gaps: list[str]) -> dict[str, object]:
    if isinstance(item, str):
        return {"path": _absolute_path(item, location)}
    if not isinstance(item, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "artifact must be a path or table", location=location
        )
    unknown = sorted(set(item) - {"source", "destination", "exclude", "service"})
    if unknown:
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            f"unsupported artifact keys: {unknown}",
            location=location,
        )
    source = item.get("source")
    if not isinstance(source, str):
        raise ConfigError(ERROR_INVALID_SCHEMA, "artifact source is required", location=location)
    row: dict[str, object] = {"path": _absolute_path(source, location)}
    service = _optional_service(item.get("service"), location)
    if service is not None and service != "main":
        row["service"] = service
    exclude = item.get("exclude") or []
    if exclude:
        if not isinstance(exclude, list) or not all(
            isinstance(part, str) and part for part in exclude
        ):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "artifact exclude must be a list of strings",
                location=location,
            )
        row["exclude"] = list(exclude)
    if item.get("destination"):
        gaps.append("artifact.destination")
    return row


def _absolute_path(value: str, location: str) -> str:
    text = value.strip()
    if not text.startswith("/") or ".." in Path(text).parts:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "artifact path must be absolute and must not contain ..",
            location=location,
        )
    return text.rstrip("/") or "/"


def _optional_service(value: object, location: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "service must be a non-empty string", location=location
        )
    return value.strip()


# --- scalars -----------------------------------------------------------------


def _map_network(env: dict[str, object], parameters: dict[str, object], *, location: str) -> None:
    if env.get("allowed_hosts"):
        raise ConfigError(
            ERROR_HARBOR_NETWORK,
            "network allowlists are not supported and are not treated as public",
            location=f"{location}.allowed_hosts",
        )
    mode = env.get("network_mode")
    if mode is None:
        allow = env.get("allow_internet")
        if allow is None:
            parameters["harbor_network"] = "public"
            return
        if not isinstance(allow, bool):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "allow_internet must be a boolean",
                location=f"{location}.allow_internet",
            )
        parameters["harbor_network"] = "public" if allow else "no-network"
        return
    if not isinstance(mode, str) or mode not in {"public", "no-network", "allowlist"}:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "network_mode must be public, no-network, or allowlist",
            location=f"{location}.network_mode",
        )
    if mode == "allowlist":
        raise ConfigError(
            ERROR_HARBOR_NETWORK,
            "network_mode allowlist is not supported and is not treated as public",
            location=f"{location}.network_mode",
        )
    parameters["harbor_network"] = mode


def _reject_phase_network(table: dict[str, object], *, location: str) -> None:
    if table.get("network_mode") is not None or table.get("allowed_hosts"):
        raise ConfigError(
            ERROR_HARBOR_NETWORK,
            f"[{location}] network overrides are not supported",
            location=f"{location}.network_mode",
        )


def _map_user(value: object, parameters: dict[str, object], *, key: str, location: str) -> None:
    if value is None:
        return
    # Agent user overrides environment user when both are set. Caller order is
    # environment then agent, so a later call replaces harbor_user.
    parameters[key] = _uid_only(value, location)


def _uid_only(value: object, location: str) -> str:
    if isinstance(value, bool) or isinstance(value, str) and not value.strip().isdigit():
        raise ConfigError(
            ERROR_HARBOR_UNSUPPORTED,
            "user must be a numeric uid; usernames are rejected",
            location=location,
        )
    if isinstance(value, int):
        if value < 0:
            raise ConfigError(ERROR_INVALID_SCHEMA, "user uid must be >= 0", location=location)
        return str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return str(int(value.strip()))
    raise ConfigError(
        ERROR_HARBOR_UNSUPPORTED,
        "user must be a numeric uid; usernames are rejected",
        location=location,
    )


def _copy_resources(env: dict[str, object], parameters: dict[str, object], *, prefix: str) -> None:
    if "cpus" in env and env.get("cpus") not in (None, 0):
        parameters[f"{prefix}cpus" if prefix else "cpus"] = env["cpus"]
    memory = env.get("memory_mb")
    if memory is None and "memory" in env:
        memory = _size_to_mb(env.get("memory"), "environment.memory")
    if isinstance(memory, int | float) and not isinstance(memory, bool) and memory:
        parameters["memory_mb" if not prefix else f"{prefix}memory_mb"] = int(memory)
    gpus = env.get("gpus")
    if isinstance(gpus, int) and not isinstance(gpus, bool) and gpus > 0:
        parameters["gpus" if not prefix else f"{prefix}gpus"] = gpus
    gpu_types = env.get("gpu_types")
    if gpu_types:
        parameters["gpu_types"] = gpu_types
    verifier_gpus = env.get("verifier_gpus")
    if isinstance(verifier_gpus, int) and not isinstance(verifier_gpus, bool) and verifier_gpus > 0:
        parameters["verifier_gpus"] = verifier_gpus


def _size_to_mb(value: object, location: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if not isinstance(value, str) or not _SIZE_RE.fullmatch(value.strip()):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "memory must be a number of MB or a size like 512M or 2G",
            location=location,
        )
    match = _SIZE_RE.fullmatch(value.strip())
    assert match is not None
    number = float(match.group(1))
    unit = match.group(2).upper()
    if unit == "G":
        return int(number * 1024)
    if unit == "M":
        return int(number)
    return int(number / 1024)


def _positive_seconds(value: object, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "timeout must be a positive number of seconds", location=location
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigError(ERROR_INVALID_SCHEMA, "timeout must be finite", location=location)
    if value <= 0:
        raise ConfigError(ERROR_INVALID_SCHEMA, "timeout must be > 0", location=location)
    return int(math.ceil(float(value)))


def _string_map(value: object, *, location: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "env must be a table of strings", location=location)
    out: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "env keys and values must be strings", location=location
            )
        out[key] = item
    return out
