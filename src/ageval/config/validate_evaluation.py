"""Evaluation section, collect rules, and named scoring environment validation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from ageval.config.constants import EVALUATE_ENVIRONMENT_NAME_PATTERN
from ageval.config.digest import normalize_package_relpath
from ageval.config.errors import (
    ERROR_INVALID_SCHEMA,
    ERROR_MISSING_REFERENCE,
    ERROR_PATH_OUTSIDE_PACKAGE,
    ConfigError,
)
from ageval.config.ports import PackageReader
from ageval.config.schema_types import (
    CollectRow,
    EvalEnvironmentRef,
    EvaluationEnvironmentSpec,
    EvaluationSpec,
)

EVALUATION_KEYS = frozenset({"entrypoint", "inputs", "docker_image", "environments", "collect"})
EVALUATION_ENVIRONMENT_KEYS = frozenset({"dockerfile", "docker_image", "context"})
_COLLECT_KEYS = frozenset({"path", "service", "command", "timeout_sec", "exclude"})
_COLLECT_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_EVALUATE_ENVIRONMENT_NAME = re.compile(EVALUATE_ENVIRONMENT_NAME_PATTERN)


def normalize_collect(raw: object) -> list[CollectRow]:
    """Return lock rows for ``evaluation.collect``. An empty list stores nothing."""
    if not isinstance(raw, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect must be a list",
            location="/evaluation/collect",
        )
    return [_one_collect(item, f"/evaluation/collect/{idx}") for idx, item in enumerate(raw)]


def _one_collect(item: object, loc: str) -> CollectRow:
    if not isinstance(item, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect item must be a mapping",
            location=loc,
        )
    unknown = sorted(set(item) - _COLLECT_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown evaluation.collect keys: {unknown}",
            location=loc,
        )
    path = _collect_path(item.get("path"), f"{loc}/path") if "path" in item else None
    service = _collect_service(item.get("service"), f"{loc}/service") if "service" in item else None
    command = _collect_command(item.get("command"), f"{loc}/command") if "command" in item else None
    if path is None and command is None:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect item requires path or command",
            location=loc,
        )
    row: CollectRow = {}
    if path is not None:
        row["path"] = path
    if service is not None:
        row["service"] = service
    if command is not None:
        row["command"] = command
    if "timeout_sec" in item:
        row["timeout_sec"] = _collect_timeout(item.get("timeout_sec"), f"{loc}/timeout_sec")
    if "exclude" in item:
        if path is None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation.collect exclude requires path",
                location=f"{loc}/exclude",
            )
        row["exclude"] = _collect_exclude(item.get("exclude"), f"{loc}/exclude")
    return row


def _collect_path(raw: object, loc: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect path must be an absolute path",
            location=loc,
        )
    pure = PurePosixPath(raw.strip())
    if not pure.is_absolute() or any(part in {".", ".."} for part in pure.parts):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect path must be an absolute path without ..",
            location=loc,
        )
    text = pure.as_posix()
    if text != "/":
        text = text.rstrip("/")
    return text


def _collect_service(raw: object, loc: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect service must be a non-empty name",
            location=loc,
        )
    name = raw.strip()
    if _COLLECT_SERVICE_RE.fullmatch(name) is None:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect service must match [A-Za-z0-9][A-Za-z0-9_.-]{0,62}",
            location=loc,
        )
    return name


def _collect_command(raw: object, loc: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect command must be a non-empty string",
            location=loc,
        )
    return raw


def _collect_timeout(raw: object, loc: str) -> int | float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect timeout_sec must be a positive number",
            location=loc,
        )
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)
    return raw


def _collect_exclude(raw: object, loc: str) -> list[str]:
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(part, str) and part.strip() for part in raw)
    ):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.collect exclude must be a list of non-empty strings",
            location=loc,
        )
    return [str(part) for part in raw]


def validate_evaluation(
    evaluation: object,
    *,
    artifact_ids: set[str],
    reader: PackageReader,
    root: Path,
) -> EvaluationSpec:
    """Validate ``evaluation`` and return an immutable ``EvaluationSpec``."""
    if not isinstance(evaluation, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "evaluation must be a mapping", location="/evaluation"
        )
    unknown = sorted(set(evaluation) - EVALUATION_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown evaluation keys: {unknown}",
            location="/evaluation",
        )
    docker_image = evaluation.get("docker_image")
    if docker_image is not None and (not isinstance(docker_image, str) or not docker_image.strip()):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.docker_image must be a non-empty image tag",
            location="/evaluation/docker_image",
        )
    entrypoint = evaluation.get("entrypoint")
    if entrypoint is not None and (not isinstance(entrypoint, str) or ":" not in entrypoint):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.entrypoint must be module:function",
            location="/evaluation/entrypoint",
        )
    inputs = evaluation.get("inputs", [])
    if not isinstance(inputs, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.inputs must be a list",
            location="/evaluation/inputs",
        )
    parsed_inputs: list[Mapping[str, object]] = []
    for idx, inp in enumerate(inputs):
        loc = f"/evaluation/inputs/{idx}"
        if not isinstance(inp, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "evaluation input must be a mapping", location=loc
            )
        unknown_input = sorted(set(inp) - {"artifact", "package_path", "target"})
        if unknown_input:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown evaluation input keys: {unknown_input}",
                location=loc,
            )
        if "artifact" in inp and inp["artifact"] not in artifact_ids:
            raise ConfigError(
                ERROR_MISSING_REFERENCE,
                f"evaluation input references unknown artifact: {inp['artifact']}",
                location=loc,
            )
        if "package_path" in inp:
            pp = inp["package_path"]
            if not isinstance(pp, str):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA, "package_path must be a string", location=loc
                )
            rel = normalize_package_relpath(pp)
            if ".." in Path(rel).parts:
                raise ConfigError(
                    ERROR_PATH_OUTSIDE_PACKAGE, f"path escapes package: {pp}", location=loc
                )
        parsed_inputs.append(MappingProxyType({str(k): v for k, v in inp.items()}))

    env_specs: dict[str, EvaluationEnvironmentSpec] = {}
    if "environments" in evaluation:
        env_specs = validate_evaluation_environments(
            evaluation.get("environments"),
            reader=reader,
            root=root,
        )
    collect_rows: list[CollectRow] = []
    if "collect" in evaluation:
        collect_rows = normalize_collect(evaluation.get("collect"))

    return EvaluationSpec(
        entrypoint=entrypoint if isinstance(entrypoint, str) else None,
        docker_image=docker_image.strip() if isinstance(docker_image, str) else None,
        inputs=tuple(parsed_inputs),
        environments=MappingProxyType(env_specs),
        collect=tuple(collect_rows),
    )


def validate_evaluation_environments(
    environments: object,
    *,
    reader: PackageReader,
    root: Path,
) -> dict[str, EvaluationEnvironmentSpec]:
    """Validate ``evaluation.environments`` named scoring box recipes."""
    if not isinstance(environments, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.environments must be a mapping",
            location="/evaluation/environments",
        )
    if not environments:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluation.environments must not be empty",
            location="/evaluation/environments",
        )
    out: dict[str, EvaluationEnvironmentSpec] = {}
    for name, recipe in environments.items():
        loc = f"/evaluation/environments/{name}"
        if not isinstance(name, str) or not _EVALUATE_ENVIRONMENT_NAME.fullmatch(name):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation environment name must match [a-z][a-z0-9_-]*",
                location=loc,
            )
        if not isinstance(recipe, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation environment recipe must be a mapping",
                location=loc,
            )
        unknown = sorted(set(recipe) - EVALUATION_ENVIRONMENT_KEYS)
        if unknown:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown evaluation environment keys: {unknown}",
                location=loc,
            )
        dockerfile = recipe.get("dockerfile")
        docker_image = recipe.get("docker_image")
        if dockerfile is None and docker_image is None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation environment requires dockerfile or docker_image",
                location=loc,
            )
        image_clean: str | None = None
        if docker_image is not None:
            if not isinstance(docker_image, str) or not docker_image.strip():
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "evaluation environment docker_image must be a non-empty image tag",
                    location=f"{loc}/docker_image",
                )
            image_clean = docker_image.strip()
        context = recipe.get("context")
        context_rel: str | None = None
        if context is not None:
            if not isinstance(context, str) or not context.strip():
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "evaluation environment context must be a relative directory",
                    location=f"{loc}/context",
                )
            context_rel = normalize_package_relpath(context)
            if ".." in Path(context_rel).parts or context_rel.startswith("/"):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "evaluation environment context must stay inside the task",
                    location=f"{loc}/context",
                )
        dockerfile_rel: str | None = None
        if dockerfile is not None:
            if not isinstance(dockerfile, str) or not dockerfile.strip():
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "evaluation environment dockerfile must be a non-empty path",
                    location=f"{loc}/dockerfile",
                )
            rel = normalize_package_relpath(dockerfile)
            if Path(rel).parts[:1] == ("evaluation",):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "evaluation environment dockerfile must not live under evaluation/",
                    location=f"{loc}/dockerfile",
                )
            if not reader.exists(root, rel):
                raise ConfigError(
                    ERROR_MISSING_REFERENCE,
                    f"evaluation environment dockerfile missing: {rel}",
                    location=f"{loc}/dockerfile",
                )
            if context_rel is not None:
                prefix = Path(context_rel).parts
                if Path(rel).parts[: len(prefix)] != prefix:
                    raise ConfigError(
                        ERROR_INVALID_SCHEMA,
                        "evaluation environment dockerfile must live inside context",
                        location=f"{loc}/context",
                    )
            dockerfile_rel = rel
        out[name] = EvaluationEnvironmentSpec(
            dockerfile=dockerfile_rel,
            docker_image=image_clean,
            context=context_rel,
        )
    return out


def collect_evaluation_environments(
    named: Mapping[str, object],
) -> dict[str, EvalEnvironmentRef]:
    """Collect normalized package-relative recipe refs for ``evaluation.environments``."""
    out: dict[str, EvalEnvironmentRef] = {}
    for name, recipe in named.items():
        if not isinstance(name, str) or not isinstance(recipe, dict):
            continue
        entry: EvalEnvironmentRef = {}
        dockerfile = recipe.get("dockerfile")
        if isinstance(dockerfile, str) and dockerfile.strip():
            entry["dockerfile"] = normalize_package_relpath(dockerfile)
        docker_image = recipe.get("docker_image")
        if isinstance(docker_image, str) and docker_image.strip():
            entry["docker_image"] = docker_image.strip()
        context = recipe.get("context")
        if isinstance(context, str) and context.strip():
            entry["context"] = normalize_package_relpath(context)
        if entry:
            out[name] = entry
    return out
