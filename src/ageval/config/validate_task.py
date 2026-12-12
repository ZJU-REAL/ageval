"""Task document validation (``ageval.task/1``) and resolved reference collection."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from ageval.config.capabilities import CapabilityCatalog
from ageval.config.constants import (
    COMPOSE_DEFAULT,
    DOCKERFILE_DEFAULT,
    EVALUATE_DOCKERFILE_DEFAULT,
    EVALUATION_DIR,
    EVALUATOR_ENTRYPOINT_DEFAULT,
    EVALUATOR_MODULE_FILE,
    REJECTED_TASK_KEYS,
    RUN_ENTRYPOINT_DEFAULT,
    RUN_MODULE_FILE,
    SEED_DIR,
    SETUP_SCRIPT_DEFAULT,
)
from ageval.config.digest import normalize_package_relpath
from ageval.config.errors import (
    ERROR_INVALID_FORMAT,
    ERROR_INVALID_SCHEMA,
    ERROR_MISSING_REFERENCE,
    ERROR_UNKNOWN_PROFILE,
    ERROR_UNKNOWN_TASK,
    ERROR_UNSUPPORTED_CAPABILITY,
    ConfigError,
)
from ageval.config.ports import PackageReader
from ageval.config.resources import parse_task_resources
from ageval.config.schema_types import (
    PublishableArtifactSpec,
    ResolvedArtifactRef,
    ResolvedEvalInputRef,
    ResolvedReferencesDict,
    TaskLimitsSpec,
    TaskSpec,
)
from ageval.config.validate_common import assert_json_compatible
from ageval.config.validate_evaluation import (
    collect_evaluation_environments,
    normalize_collect,
    validate_evaluation,
)
from ageval.config.validate_mcp import validate_mcp_servers
from ageval.config.validate_profiles import validate_task_profiles
from ageval.environments.protocol import CAPABILITY_NAMES

ALLOWED_TASK_KEYS = frozenset(
    {
        "format",
        "task_id",
        "description",
        "parameters",
        "agent_profiles",
        "requires",
        "limits",
        "artifacts",
        "evaluation",
        "provenance",
        "mcp_servers",
    }
)

ALLOWED_LIMIT_KEYS = frozenset(
    {
        "wall_time_seconds",
        "environment_seconds",
        "evaluate_seconds",
        "agent_invocations",
        "agent_concurrency",
    }
)
PUBLISHABLE_KEYS = frozenset({"id", "path", "kind", "exclude"})
PUBLISHABLE_KINDS = frozenset({"file", "tree"})


def validate_task_document(
    reader: PackageReader,
    doc: Mapping[str, object],
    *,
    task_id: str,
    root: Path,
    capabilities: CapabilityCatalog,
    require_task_scripts: bool = True,
) -> TaskSpec:
    """Validate a merged ``ageval.task/1`` document and return its ``TaskSpec``."""
    reject_retired_keys(doc)

    fmt = doc.get("format")
    if not isinstance(fmt, str) or not fmt:
        raise ConfigError(ERROR_INVALID_FORMAT, "missing or invalid format", location="/format")
    if not capabilities.supports_format(fmt):
        raise ConfigError(
            ERROR_INVALID_FORMAT,
            f"unsupported format: {fmt}",
            location="/format",
        )

    unknown = sorted(set(doc) - ALLOWED_TASK_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown task keys: {unknown}",
            location="/",
        )

    yaml_task = doc.get("task_id")
    if not isinstance(yaml_task, str) or not yaml_task:
        raise ConfigError(ERROR_INVALID_SCHEMA, "missing task_id", location="/task_id")
    if yaml_task != task_id:
        raise ConfigError(
            ERROR_UNKNOWN_TASK,
            f"task_id mismatch: cli={task_id!r} yaml={yaml_task!r}",
            location="/task_id",
        )

    if require_task_scripts and not reader.exists(root, RUN_MODULE_FILE):
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            f"{RUN_MODULE_FILE} not found (a task must ship its run phase entry)",
            location=RUN_MODULE_FILE,
        )
    if require_task_scripts and not reader.exists(root, EVALUATOR_MODULE_FILE):
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            f"{EVALUATOR_MODULE_FILE} not found (PASS may only come from an evaluator)",
            location=EVALUATOR_MODULE_FILE,
        )

    parameters = doc.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "parameters must be a mapping", location="/parameters"
        )
    assert_json_compatible(parameters, "/parameters")

    profile_ids = validate_task_profiles(doc, capabilities=capabilities)
    validate_parameter_model_refs(parameters, profile_ids)
    parse_task_resources(parameters)
    requires_env = validate_requires(doc.get("requires"))
    limits_spec = validate_limits(doc.get("limits"))
    artifacts = validate_artifacts(doc.get("artifacts"))
    artifact_ids = {item.id for item in artifacts}
    evaluation_spec = validate_evaluation(
        doc.get("evaluation"),
        artifact_ids=artifact_ids,
        reader=reader,
        root=root,
    )
    mcp_servers = validate_mcp_servers(doc.get("mcp_servers"))

    desc = doc.get("description")
    return TaskSpec(
        format=fmt,
        task_id=yaml_task,
        description=desc if isinstance(desc, str) else None,
        parameters=MappingProxyType(dict(parameters)),
        profile_ids=frozenset(profile_ids),
        requires_environment=requires_env,
        limits=limits_spec,
        artifacts=artifacts,
        evaluation=evaluation_spec,
        mcp_servers=mcp_servers,
    )


def reject_retired_keys(doc: Mapping[str, object]) -> None:
    """Fail closed on keys retired from ``ageval.task/1``."""
    for key, hint in REJECTED_TASK_KEYS.items():
        if key in doc:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"task.yaml key {key!r} is not part of ageval.task/1: {hint}",
                location=f"/{key}",
            )


def validate_parameter_model_refs(
    parameters: Mapping[str, object],
    profile_ids: set[str],
) -> None:
    """``parameters.active_profile`` must name a role slot the task declared."""
    active = parameters.get("active_profile")
    if active is None:
        return
    if not isinstance(active, str) or not active.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "parameters.active_profile must be a role slot id",
            location="/parameters/active_profile",
        )
    if active.strip() not in profile_ids:
        raise ConfigError(
            ERROR_UNKNOWN_PROFILE,
            f"unknown agent profile reference: {active.strip()}",
            location="/parameters/active_profile",
        )


def validate_requires(requires: object) -> tuple[str, ...]:
    """``requires.environment`` names capabilities the box must deliver."""
    if requires is None:
        return ()
    if not isinstance(requires, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "requires must be a mapping", location="/requires")
    unknown = sorted(set(requires) - {"environment"})
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown requires keys: {unknown}",
            location="/requires",
        )
    caps = requires.get("environment") or []
    if not isinstance(caps, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "requires.environment must be a list of capability names",
            location="/requires/environment",
        )
    cap_names = [str(c) for c in caps]
    bad = sorted(set(cap_names) - CAPABILITY_NAMES)
    if bad:
        raise ConfigError(
            ERROR_UNSUPPORTED_CAPABILITY,
            f"unknown environment capabilities: {bad} (known: {sorted(CAPABILITY_NAMES)})",
            location="/requires/environment",
        )
    return tuple(cap_names)


def validate_limits(limits: object) -> TaskLimitsSpec:
    """Validate ``limits`` and return an immutable ``TaskLimitsSpec``."""
    if not isinstance(limits, dict):
        raise ConfigError(ERROR_INVALID_SCHEMA, "limits must be a mapping", location="/limits")
    unknown = sorted(set(limits) - ALLOWED_LIMIT_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown limits keys: {unknown} (known: {sorted(ALLOWED_LIMIT_KEYS)})",
            location="/limits",
        )
    values: dict[str, int] = {}
    for key in sorted(ALLOWED_LIMIT_KEYS):
        if key not in limits:
            continue
        val = limits[key]
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"limits.{key} must be a non-negative integer",
                location=f"/limits/{key}",
            )
        if key == "agent_concurrency" and val < 1:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "limits.agent_concurrency must be a positive integer",
                location="/limits/agent_concurrency",
            )
        values[key] = val
    return TaskLimitsSpec(
        wall_time_seconds=values.get("wall_time_seconds"),
        environment_seconds=values.get("environment_seconds"),
        evaluate_seconds=values.get("evaluate_seconds"),
        agent_invocations=values.get("agent_invocations"),
        agent_concurrency=values.get("agent_concurrency"),
    )


def validate_artifacts(artifacts: object) -> tuple[PublishableArtifactSpec, ...]:
    """Validate ``artifacts.publishable`` and return immutable specs."""
    if not isinstance(artifacts, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "artifacts must be a mapping", location="/artifacts"
        )
    publishable = artifacts.get("publishable", [])
    if not isinstance(publishable, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "artifacts.publishable must be a list",
            location="/artifacts/publishable",
        )
    specs: list[PublishableArtifactSpec] = []
    for idx, item in enumerate(publishable):
        loc = f"/artifacts/publishable/{idx}"
        if not isinstance(item, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "artifact entry must be a mapping", location=loc
            )
        unknown = sorted(set(item) - PUBLISHABLE_KEYS)
        if unknown:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown artifacts.publishable keys: {unknown}",
                location=loc,
            )
        aid = item.get("id")
        if not isinstance(aid, str) or not aid:
            raise ConfigError(ERROR_INVALID_SCHEMA, "artifact.id required", location=f"{loc}/id")
        path = item.get("path")
        if not isinstance(path, str) or not path:
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "artifact.path required", location=f"{loc}/path"
            )
        norm_path = normalize_package_relpath(path)
        kind = item.get("kind")
        if kind is None:
            kind_s = "file"
        elif not isinstance(kind, str) or kind not in PUBLISHABLE_KINDS:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "artifact.kind must be file or tree",
                location=f"{loc}/kind",
            )
        else:
            kind_s = kind
        exclude = item.get("exclude")
        exclude_tuple: tuple[str, ...] = ()
        if exclude is not None:
            if kind_s != "tree":
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "artifact.exclude is only valid with kind: tree",
                    location=f"{loc}/exclude",
                )
            if not isinstance(exclude, list) or not all(
                isinstance(part, str) and part.strip() for part in exclude
            ):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "artifact.exclude must be a list of non-empty strings",
                    location=f"{loc}/exclude",
                )
            exclude_tuple = tuple(str(part) for part in exclude)
        specs.append(
            PublishableArtifactSpec(
                id=aid,
                path=norm_path,
                kind=kind_s,
                exclude=exclude_tuple,
            )
        )
    return tuple(specs)


def collect_resolved_references(
    reader: PackageReader,
    doc: Mapping[str, object],
    root: Path,
) -> ResolvedReferencesDict:
    """Resolve the file-based defaults: what the task ships is what runs."""
    raw_eval = doc.get("evaluation")
    evaluation: Mapping[str, object] = raw_eval if isinstance(raw_eval, Mapping) else {}
    artifacts_out: list[ResolvedArtifactRef] = []
    eval_inputs_out: list[ResolvedEvalInputRef] = []
    refs: ResolvedReferencesDict = {
        "run_entrypoint": RUN_ENTRYPOINT_DEFAULT,
        "run_module_file": RUN_MODULE_FILE,
        "evaluation_entrypoint": str(evaluation.get("entrypoint") or EVALUATOR_ENTRYPOINT_DEFAULT),
        "evaluation_module_file": EVALUATOR_MODULE_FILE,
        "artifacts": artifacts_out,
        "evaluation_inputs": eval_inputs_out,
    }
    if reader.exists(root, DOCKERFILE_DEFAULT):
        refs["environment_dockerfile"] = DOCKERFILE_DEFAULT
    if reader.exists(root, EVALUATE_DOCKERFILE_DEFAULT):
        refs["environment_evaluate_dockerfile"] = EVALUATE_DOCKERFILE_DEFAULT
    if reader.exists(root, COMPOSE_DEFAULT):
        refs["environment_compose"] = COMPOSE_DEFAULT
    if reader.exists(root, SETUP_SCRIPT_DEFAULT):
        refs["environment_setup"] = SETUP_SCRIPT_DEFAULT
    if reader.exists(root, SEED_DIR):
        refs["seed_dir"] = SEED_DIR
    if reader.exists(root, EVALUATION_DIR):
        refs["evaluation_dir"] = EVALUATION_DIR
    eval_image = evaluation.get("docker_image")
    if isinstance(eval_image, str) and eval_image.strip():
        refs["evaluation_docker_image"] = eval_image.strip()
    named = evaluation.get("environments")
    if isinstance(named, Mapping) and named:
        refs["evaluation_environments"] = collect_evaluation_environments(named)
    raw_artifacts = doc.get("artifacts")
    publishable = raw_artifacts.get("publishable") if isinstance(raw_artifacts, Mapping) else None
    if isinstance(publishable, list):
        for item in publishable:
            if isinstance(item, Mapping):
                row: ResolvedArtifactRef = {
                    "id": str(item.get("id") or ""),
                    "path": normalize_package_relpath(str(item.get("path", ""))),
                }
                kind = item.get("kind")
                if isinstance(kind, str) and kind.strip() and kind != "file":
                    row["kind"] = kind.strip()
                exclude = item.get("exclude")
                if isinstance(exclude, list) and exclude:
                    row["exclude"] = [str(part) for part in exclude]
                artifacts_out.append(row)
    if "collect" in evaluation:
        rows = normalize_collect(evaluation.get("collect"))
        if rows:
            refs["evaluation_collect"] = rows
    raw_inputs = evaluation.get("inputs")
    if isinstance(raw_inputs, list):
        for inp in raw_inputs:
            if not isinstance(inp, Mapping):
                continue
            entry: ResolvedEvalInputRef = {}
            if "artifact" in inp:
                entry["artifact"] = str(inp["artifact"])
            if "package_path" in inp:
                entry["package_path"] = normalize_package_relpath(str(inp["package_path"]))
            if "target" in inp:
                entry["target"] = str(inp["target"])
            eval_inputs_out.append(entry)
    return refs
