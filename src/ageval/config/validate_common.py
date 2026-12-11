"""Shared structural validation helpers for Config Core."""

from __future__ import annotations

from pathlib import Path

from ageval.config.constants import ALLOWED_TOP_LEVEL_DIRS, ALLOWED_TOP_LEVEL_FILES
from ageval.config.errors import (
    ERROR_INVALID_PACKAGE,
    ERROR_INVALID_SCHEMA,
    ERROR_UNKNOWN_PACKAGE_PATH,
    ConfigError,
)
from ageval.config.ports import PackageReader


def validate_top_level_layout(reader: PackageReader, root: Path) -> None:
    """Fail closed if a task package contains unknown top-level entries."""
    try:
        names = reader.list_top_level(root)
    except OSError as exc:
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"cannot list package root: {exc}",
            location=str(root),
        ) from exc

    for name in names:
        if name.startswith(".") or name == "__pycache__":
            continue
        path = root / name
        if path.is_dir():
            if name not in ALLOWED_TOP_LEVEL_DIRS:
                raise ConfigError(
                    ERROR_UNKNOWN_PACKAGE_PATH,
                    f"unknown top-level directory: {name}",
                    location=name,
                )
        elif name not in ALLOWED_TOP_LEVEL_FILES:
            raise ConfigError(
                ERROR_UNKNOWN_PACKAGE_PATH,
                f"unknown top-level file: {name}",
                location=name,
            )


def assert_json_compatible(value: object, location: str) -> None:
    """Ensure a parsed YAML subtree contains only JSON-compatible types."""
    if value is None or isinstance(value, str | int | float | bool):
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            assert_json_compatible(item, f"{location}/{i}")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "mapping keys must be strings",
                    location=location,
                )
            assert_json_compatible(v, f"{location}/{k}")
        return
    raise ConfigError(
        ERROR_INVALID_SCHEMA,
        f"unsupported value type: {type(value).__name__}",
        location=location,
    )
