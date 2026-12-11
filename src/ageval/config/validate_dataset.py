"""Dataset manifest schema validation (``ageval.dataset/1``)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from ageval.config.errors import ERROR_INVALID_FORMAT, ERROR_INVALID_SCHEMA, ConfigError
from ageval.config.provenance import validate_provenance
from ageval.config.schema_types import (
    DatasetAsset,
    DatasetDefaults,
    DatasetManifest,
    ProvenanceDict,
)

DATASET_FORMAT = "ageval.dataset/1"
DEFAULT_TASKS_ROOT = "tasks"

# dataset_id charset (case-sensitive; prefer lowercase). See docs/design/02.
_DATASET_ID_RE = re.compile(r"^[a-z0-9]([a-z0-9._/-]*[a-z0-9])?$")

# Task fields belong to a member ``task.yaml``, never to the dataset root.
_FORBIDDEN_DATASET_ROOT_KEYS = frozenset(
    {
        "task_id",
        "parameters",
        "agent_profiles",
        "environment",
        "requires",
        "limits",
        "artifacts",
        "evaluation",
    }
)

_DEFAULTS_ALLOWLIST = frozenset({"max_concurrent_tasks"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ASSET_URL_PREFIXES = ("https://", "http://", "file://")
_ALLOWED_TOP_KEYS = frozenset(
    {
        "format",
        "dataset_id",
        "version",
        "tasks",
        "description",
        "defaults",
        "provenance",
        "assets",
        "prepare",
    }
)


def validate_dataset_id(dataset_id: str) -> None:
    """Fail closed if *dataset_id* violates frozen charset rules (design/02)."""
    if not isinstance(dataset_id, str) or not dataset_id:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id must be a non-empty string",
            location="/dataset_id",
        )
    if len(dataset_id) > 128:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id length must be 1–128",
            location="/dataset_id",
        )
    if ".." in dataset_id or "//" in dataset_id:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id must not contain '..' or '//'",
            location="/dataset_id",
        )
    if dataset_id.startswith("/") or dataset_id.endswith("/"):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id must not start or end with '/'",
            location="/dataset_id",
        )
    if not _DATASET_ID_RE.fullmatch(dataset_id):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id charset invalid (expected ^[a-z0-9]([a-z0-9._/-]*[a-z0-9])?$)",
            location="/dataset_id",
        )


def _validate_asset_relpath(value: object, *, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "asset path must be a non-empty string", location=location
        )
    text = value.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if text.startswith("/") or ".." in Path(text).parts or not text:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "asset path must be relative to the dataset root without '..'",
            location=location,
        )
    return text


def _parse_assets(raw: object) -> tuple[DatasetAsset, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(ERROR_INVALID_SCHEMA, "assets must be a list", location="/assets")
    out: list[DatasetAsset] = []
    for i, item in enumerate(raw):
        loc = f"/assets/{i}"
        if not isinstance(item, dict):
            raise ConfigError(ERROR_INVALID_SCHEMA, "asset must be a mapping", location=loc)
        unknown = set(item) - {"path", "url", "sha256"}
        if unknown:
            raise ConfigError(
                ERROR_INVALID_SCHEMA, f"unknown asset keys: {sorted(unknown)}", location=loc
            )
        path = _validate_asset_relpath(item.get("path"), location=f"{loc}/path")
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(_ASSET_URL_PREFIXES):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "asset url must start with https://, http:// or file://",
                location=f"{loc}/url",
            )
        sha = item.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "asset sha256 must be 64 lowercase hex characters",
                location=f"{loc}/sha256",
            )
        out.append(DatasetAsset(path=path, url=url, sha256=sha))
    return tuple(out)


def _parse_prepare(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "prepare must be a non-empty string", location="/prepare"
        )
    text = raw.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if text.startswith("/") or ".." in Path(text).parts or not text:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "prepare must be relative to the dataset root without '..'",
            location="/prepare",
        )
    return text


def parse_dataset_manifest(raw: Mapping[str, object]) -> DatasetManifest:
    """Validate a raw ``ageval.dataset/1`` mapping into an immutable ``DatasetManifest``."""
    fmt = raw.get("format")
    if not isinstance(fmt, str) or not fmt:
        raise ConfigError(
            ERROR_INVALID_FORMAT,
            "missing or invalid format",
            location="/format",
        )
    if fmt != DATASET_FORMAT:
        # Common mistake: pointing CLI at a task member (task schema).
        if fmt == "ageval.task/1":
            raise ConfigError(
                ERROR_INVALID_FORMAT,
                "expected ageval.dataset/1 at dataset root; got ageval.task/1 "
                "(pass the dataset root, not a task member directory)",
                location="/format",
            )
        raise ConfigError(
            ERROR_INVALID_FORMAT,
            f"unsupported dataset format: {fmt}",
            location="/format",
        )

    for forbidden in _FORBIDDEN_DATASET_ROOT_KEYS:
        if forbidden in raw:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"dataset root must not declare task field {forbidden!r}",
                location=f"/{forbidden}",
            )

    dataset_id = raw.get("dataset_id")
    if not isinstance(dataset_id, str):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "dataset_id required",
            location="/dataset_id",
        )
    validate_dataset_id(dataset_id)

    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "version must be a non-empty string",
            location="/version",
        )

    tasks_block = raw.get("tasks")
    tasks_root = DEFAULT_TASKS_ROOT
    if tasks_block is not None:
        if not isinstance(tasks_block, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "tasks must be a mapping",
                location="/tasks",
            )
        root_val = tasks_block.get("root", DEFAULT_TASKS_ROOT)
        if not isinstance(root_val, str) or not root_val.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "tasks.root must be a non-empty string",
                location="/tasks/root",
            )
        tasks_root = root_val.strip().replace("\\", "/").strip("/")
        if not tasks_root or ".." in Path(tasks_root).parts or tasks_root.startswith("/"):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "tasks.root must be a relative path without '..'",
                location="/tasks/root",
            )
        unknown_tasks_keys = set(tasks_block) - {"root"}
        if unknown_tasks_keys:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown tasks keys: {sorted(unknown_tasks_keys)}",
                location="/tasks",
            )

    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "description must be a string when set",
            location="/description",
        )

    defaults_obj: DatasetDefaults | None = None
    defaults_raw = raw.get("defaults")
    if defaults_raw is not None:
        if not isinstance(defaults_raw, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "defaults must be a mapping",
                location="/defaults",
            )
        unknown_defaults = set(defaults_raw) - _DEFAULTS_ALLOWLIST
        if unknown_defaults:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown defaults keys (allowlist is {sorted(_DEFAULTS_ALLOWLIST)}): "
                f"{sorted(unknown_defaults)}",
                location="/defaults",
            )
        mct = defaults_raw.get("max_concurrent_tasks")
        if mct is not None and (not isinstance(mct, int) or isinstance(mct, bool) or mct < 1):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "defaults.max_concurrent_tasks must be an integer ≥ 1",
                location="/defaults/max_concurrent_tasks",
            )
        defaults_obj = DatasetDefaults(max_concurrent_tasks=mct)

    provenance_obj: ProvenanceDict | None = None
    if "provenance" in raw:
        provenance_obj = validate_provenance(raw.get("provenance"), location="/provenance")

    assets_obj = _parse_assets(raw.get("assets"))
    prepare_obj = _parse_prepare(raw.get("prepare"))

    unknown_top = set(raw) - _ALLOWED_TOP_KEYS
    if unknown_top:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown dataset root keys: {sorted(unknown_top)}",
            location="/",
        )

    return DatasetManifest(
        format=fmt,
        dataset_id=dataset_id,
        version=version.strip(),
        tasks_root=tasks_root,
        description=description,
        defaults=defaults_obj,
        provenance=provenance_obj,
        assets=assets_obj,
        prepare=prepare_obj,
    )
