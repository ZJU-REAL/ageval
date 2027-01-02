"""Local Viewer preview of declared binding.overlays (Dataset files)."""

from __future__ import annotations

import mimetypes
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ageval.config.errors import ERROR_INVALID_PACKAGE, ERROR_PATH_OUTSIDE_PACKAGE, ConfigError
from ageval.config.overlay_files import (
    iter_overlay_files,
    normalize_overlay_path,
    overlay_paths_from_job_overlay,
    parse_overlay_paths,
    resolve_overlay_target,
)
from ageval.viewer.trials.constants import (
    MAX_FILE_BYTES,
    is_preview_text,
    is_secret_basename,
)


def _reject_credentials(relative: str) -> None:
    if "credentials" in Path(relative).parts:
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            "credentials are not served",
            location=relative,
        )


def declared_overlay_paths(
    dataset_root: Path,
    overlay: Mapping[str, Any] | None,
) -> list[str]:
    """Prefer the job's job_overlay list; else Dataset-root profiles.yaml."""
    listed = overlay_paths_from_job_overlay(overlay)
    if listed:
        return listed
    path = dataset_root.expanduser().resolve(strict=False) / "profiles.yaml"
    if not path.is_file():
        return []
    from ageval.config.profiles import load_job_document

    job = load_job_document(path)
    raw: list[str] = []
    for row in job.profiles.values():
        if not isinstance(row, Mapping):
            continue
        items = row.get("overlays")
        if isinstance(items, list):
            raw.extend(str(item).strip() for item in items if str(item).strip())
    if not raw:
        return []
    return parse_overlay_paths(raw, location="profiles.yaml:/overlays")


def list_overlay_files(dataset_root: Path, prefixes: Sequence[str]) -> dict[str, Any]:
    root = dataset_root.expanduser().resolve(strict=False)
    paths = parse_overlay_paths(list(prefixes), location="/overlays")
    files = iter_overlay_files(root, paths, location="/overlays") if paths else []
    items: list[dict[str, object]] = []
    for item in files:
        rel = item.relative_to(root).as_posix()
        if "credentials" in Path(rel).parts:
            continue
        items.append(
            {
                "path": rel,
                "name": item.name,
                "type": "file",
                "size": item.stat().st_size,
            }
        )
    return {"ok": True, "items": items, "prefixes": paths}


def read_overlay_file(
    dataset_root: Path,
    relpath: str,
    prefixes: Sequence[str],
) -> dict[str, Any]:
    root = dataset_root.expanduser().resolve(strict=False)
    allowed = parse_overlay_paths(list(prefixes), location="/overlays")
    path = normalize_overlay_path(relpath, location="/overlays")
    _reject_credentials(path)
    if not any(path == prefix or path.startswith(f"{prefix}/") for prefix in allowed):
        raise ConfigError(
            ERROR_PATH_OUTSIDE_PACKAGE,
            "path is not in the declared overlays set",
            location=path,
        )
    target = resolve_overlay_target(root, path, location="/overlays")
    _reject_credentials(target.relative_to(root).as_posix())
    if not target.is_file():
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"overlay path is not a file: {path}",
            location=path,
        )
    size = target.stat().st_size
    mime, _ = mimetypes.guess_type(str(target))
    mime = mime or "application/octet-stream"
    if is_secret_basename(Path(path).name) or is_secret_basename(target.name):
        return {
            "ok": True,
            "path": path,
            "name": target.name,
            "size": size,
            "media_type": mime,
            "encoding": "redacted",
            "truncated": False,
            "content": None,
            "note": "secret-like filename; content not shown",
        }
    if not is_preview_text(target.name, target.suffix.lower(), mime):
        return {
            "ok": True,
            "path": path,
            "name": target.name,
            "size": size,
            "media_type": mime,
            "encoding": "binary",
            "truncated": False,
            "content": None,
            "note": "binary file; preview not shown",
        }
    with target.open("rb") as fh:
        raw = fh.read(MAX_FILE_BYTES + 1)
    truncated = size > MAX_FILE_BYTES or len(raw) > MAX_FILE_BYTES
    if len(raw) > MAX_FILE_BYTES:
        raw = raw[:MAX_FILE_BYTES]
    if b"\x00" in raw:
        return {
            "ok": True,
            "path": path,
            "name": target.name,
            "size": size,
            "media_type": mime,
            "encoding": "binary",
            "truncated": False,
            "content": None,
            "note": "binary file; preview not shown",
        }
    text = raw.decode("utf-8", errors="replace")
    payload: dict[str, object] = {
        "ok": True,
        "path": path,
        "name": target.name,
        "size": size,
        "media_type": mime,
        "encoding": "utf-8",
        "truncated": truncated,
        "content": text,
    }
    if truncated:
        payload["note"] = f"truncated to first {MAX_FILE_BYTES} bytes"
    return payload
