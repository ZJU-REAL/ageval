"""Package archive validation, previews, task summaries, blob GC, and file reads."""

from __future__ import annotations

import contextlib
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from services.registry.content.blob_io import BlobStoreProtocol, read_blob
from services.registry.content.files import (
    MAX_FILE_BYTES,
    FilePayload,
    PackageFileNotFound,
    PackageFileTooLarge,
    PackagePathError,
    build_index_from_archive,
    file_payload,
    get_or_build_index,
    normalize_package_path,
    read_member,
)
from services.registry.errors import RegistryAppError
from services.registry.packages.dto import (
    AgentPreview,
    AssetEntry,
    PackageFilesResult,
    PluginSlotEntry,
)
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.packages.rows import ReleaseRow

from ageval.config.errors import ConfigError
from ageval.plugins.manifest import PluginManifestError

PREVIEW_ERRORS = (
    OSError,
    EOFError,
    tarfile.TarError,
    ConfigError,
    PluginManifestError,
    ValueError,
    TypeError,
)


def gc_blob(packages: PackageStoreProtocol, blobs: BlobStoreProtocol, blob_digest: str) -> bool:
    if not blob_digest:
        return False
    if packages.count_package_blob_refs(blob_digest) > 0:
        return False
    return bool(blobs.delete(blob_digest, prefix="packages"))


def store_task_summary(packages: PackageStoreProtocol, archive: Path, package_digest: str) -> None:
    index = build_index_from_archive(archive.read_bytes(), package_digest=package_digest)
    tasks, has_shared = index.list_tasks()
    packages.put_package_task_summary(
        package_digest,
        has_shared=has_shared,
        tasks=tasks,
        overlay_prefixes=index.overlay_prefixes,
        description=index.description,
    )


def backfill_task_summary(
    packages: PackageStoreProtocol,
    blobs: BlobStoreProtocol,
    package_digest: str,
    blob_digest: str,
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    archive = read_blob(blobs, blob_digest, prefix="packages")
    if archive is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    try:
        index = get_or_build_index(archive, package_digest=package_digest)
    except Exception as exc:  # noqa: BLE001
        raise RegistryAppError(
            "archive_error",
            f"cannot index package: {exc}",
            http_status=500,
        ) from exc
    tasks, has_shared = index.list_tasks()
    packages.put_package_task_summary(
        package_digest,
        has_shared=has_shared,
        tasks=tasks,
        overlay_prefixes=index.overlay_prefixes,
        description=index.description,
    )
    return tasks, has_shared, index.overlay_prefixes


def gc_task_summary(packages: PackageStoreProtocol, package_digest: str) -> None:
    if not package_digest:
        return
    if packages.count_package_digest_refs(package_digest) > 0:
        return
    packages.delete_package_task_summary(package_digest)


def version_from_archive(archive: bytes) -> str:
    from ageval.config.dataset import load_dataset_manifest
    from ageval.registry.archive import extract_archive

    try:
        with tempfile.TemporaryDirectory(prefix="ageval-rel-") as tmp:
            extract_archive(archive, Path(tmp))
            man = load_dataset_manifest(Path(tmp))
            return str(man.version or "").strip()
    except Exception as exc:  # noqa: BLE001
        raise RegistryAppError(
            "invalid_archive",
            f"cannot read draft version: {exc}",
            http_status=400,
        ) from exc


def dataset_review_fields(blobs: BlobStoreProtocol, row: ReleaseRow) -> dict[str, object]:
    """Declared ``prepare`` / ``assets`` from the uploaded ageval.yaml."""
    archive = read_blob(blobs, row.blob_digest, prefix="packages")
    if archive is None:
        return {}
    try:
        data, _size, _trunc = read_member(archive, "ageval.yaml", max_bytes=262144)
        import yaml

        doc = yaml.safe_load(data.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 - review fields are best-effort
        return {}
    if not isinstance(doc, dict):
        return {}
    out: dict[str, object] = {}
    prepare = doc.get("prepare")
    if isinstance(prepare, str) and prepare.strip():
        out["prepare"] = prepare.strip().removeprefix("./")
        out["has_prepare"] = True
    assets_raw = doc.get("assets")
    if isinstance(assets_raw, list):
        assets: list[AssetEntry] = [
            {"path": str(a.get("path") or ""), "sha256": str(a.get("sha256") or "")}
            for a in assets_raw
            if isinstance(a, dict) and a.get("path")
        ]
        if assets:
            out["assets"] = assets
    return out


def attach_package_preview(
    blobs: BlobStoreProtocol, payload: dict[str, Any], row: ReleaseRow, kind: str
) -> None:
    if kind == "dataset":
        payload.update(dataset_review_fields(blobs, row))
        return
    if kind == "plugin":
        data = read_blob(blobs, row.blob_digest, prefix="packages")
        if data is not None:
            with contextlib.suppress(*PREVIEW_ERRORS):
                payload["plugin_preview"] = plugin_preview_from_archive(data)
    elif kind == "agent":
        data = read_blob(blobs, row.blob_digest, prefix="packages")
        if data is not None:
            with contextlib.suppress(*PREVIEW_ERRORS):
                payload["agent_preview"] = agent_preview_from_archive(data)


def list_archive_files(blobs: BlobStoreProtocol, row: ReleaseRow) -> PackageFilesResult:
    archive = read_blob(blobs, row.blob_digest, prefix="packages")
    if archive is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    try:
        index = get_or_build_index(archive, package_digest=row.package_digest)
    except Exception as exc:  # noqa: BLE001
        raise RegistryAppError(
            "archive_error",
            f"cannot index package: {exc}",
            http_status=500,
        ) from exc
    return {
        "dataset_id": row.dataset_id,
        "digest": row.package_digest,
        "version": row.version,
        "items": index.list_items(),
    }


def read_archive_file(blobs: BlobStoreProtocol, row: ReleaseRow, file_path: str) -> FilePayload:
    try:
        safe_path = normalize_package_path(file_path)
    except PackagePathError as exc:
        raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc
    archive = read_blob(blobs, row.blob_digest, prefix="packages")
    if archive is None:
        raise RegistryAppError("not_found", "blob missing", http_status=404)
    try:
        data, size, truncated = read_member(
            archive, safe_path, max_bytes=MAX_FILE_BYTES, allow_truncate=True
        )
    except PackagePathError as exc:
        raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc
    except PackageFileNotFound as exc:
        raise RegistryAppError(
            "not_found", f"file not found: {safe_path}", http_status=404
        ) from exc
    except PackageFileTooLarge as exc:
        raise RegistryAppError(
            "payload_too_large",
            f"file exceeds {MAX_FILE_BYTES} bytes (path={exc.path}, size={exc.size})",
            http_status=413,
            extra={"max_bytes": MAX_FILE_BYTES, "path": exc.path, "size": exc.size},
        ) from exc
    return file_payload(safe_path, data, size=size, truncated=truncated)


def _validate_extracted_package(
    tmp_path: Path,
    *,
    package_kind: str,
    media_type: str,
    package_digest: str,
) -> None:
    from ageval.registry.digest import compute_package_digest
    from ageval.registry.media_types import DATASET_MEDIA_TYPE
    from ageval.registry.plugin_package import (
        PLUGIN_MEDIA_TYPE,
        assert_plugin_package,
        compute_plugin_digest,
    )

    if package_kind == "plugin":
        if media_type != PLUGIN_MEDIA_TYPE:
            raise RegistryAppError(
                "invalid_format",
                f"plugin media_type must be {PLUGIN_MEDIA_TYPE}",
                http_status=400,
            )
        try:
            assert_plugin_package(tmp_path)
        except RegistryAppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RegistryAppError(
                "invalid_format",
                f"not a valid ageval.plugin/1: {exc}",
                http_status=400,
            ) from exc
        if (tmp_path / "ageval.yaml").is_file() and not (
            (tmp_path / "plugin.yaml").is_file() or (tmp_path / "ageval.plugin.yaml").is_file()
        ):
            raise RegistryAppError(
                "invalid_format",
                "dataset package cannot be published as plugin",
                http_status=400,
            )
        got = compute_plugin_digest(tmp_path)
    elif package_kind == "agent":
        from ageval.registry.agent_package import (
            AGENT_MEDIA_TYPE,
            assert_agent_package,
            compute_agent_digest,
        )

        if media_type != AGENT_MEDIA_TYPE:
            raise RegistryAppError(
                "invalid_format",
                f"agent media_type must be {AGENT_MEDIA_TYPE}",
                http_status=400,
            )
        try:
            assert_agent_package(tmp_path)
        except RegistryAppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RegistryAppError(
                "invalid_format",
                f"not a valid ageval.agent/1: {exc}",
                http_status=400,
            ) from exc
        got = compute_agent_digest(tmp_path)
    else:
        if media_type != DATASET_MEDIA_TYPE:
            raise RegistryAppError(
                "invalid_format",
                f"dataset media_type must be {DATASET_MEDIA_TYPE}",
                http_status=400,
            )
        if (
            (tmp_path / "plugin.yaml").is_file() or (tmp_path / "ageval.plugin.yaml").is_file()
        ) and not (tmp_path / "ageval.yaml").is_file():
            raise RegistryAppError(
                "invalid_format",
                "plugin package must use package_kind=plugin",
                http_status=400,
            )
        if (tmp_path / "agent.yaml").is_file() and not (tmp_path / "ageval.yaml").is_file():
            raise RegistryAppError(
                "invalid_format",
                "agent package must use package_kind=agent",
                http_status=400,
            )
        got = compute_package_digest(tmp_path)
    if got != package_digest:
        raise RegistryAppError(
            "digest_mismatch",
            "package digest mismatch after extract",
            http_status=400,
        )


def validate_archive(
    archive: Path,
    *,
    package_kind: str,
    media_type: str,
    package_digest: str,
) -> None:
    from ageval.registry.archive import extract_archive

    try:
        with tempfile.TemporaryDirectory(prefix="ageval-reg-") as tmp:
            tmp_path = Path(tmp)
            extract_archive(archive, tmp_path)
            _validate_extracted_package(
                tmp_path,
                package_kind=package_kind,
                media_type=media_type,
                package_digest=package_digest,
            )
    except RegistryAppError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RegistryAppError("invalid_archive", str(exc), http_status=400) from exc


def agent_preview_from_archive(archive: bytes) -> AgentPreview:
    """Secret-free agent detail preview (design/14): manifest + binding + files."""
    from ageval.agents.manifest import load_agent_manifest
    from ageval.config.profiles import project_job_overlay
    from ageval.registry.archive import extract_archive

    with tempfile.TemporaryDirectory(prefix="ageval-prev-") as tmp:
        root = Path(tmp)
        extract_archive(archive, root)
        man = load_agent_manifest(root)
        files = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        overlay = project_job_overlay({"agent": man.binding}, environment="local")
        return {
            "agent_id": man.agent_id,
            "version": man.version,
            "format": "ageval.agent/1",
            "label": man.label,
            "description": man.description,
            "tags": list(man.tags),
            "binding": overlay["agent_profiles"].get("agent", {}),
            "files": files[:200],
        }


def plugin_preview_from_archive(archive: bytes) -> dict[str, object]:
    from ageval.plugins.manifest import load_manifest
    from ageval.registry.archive import extract_archive

    with tempfile.TemporaryDirectory(prefix="ageval-prev-") as tmp:
        root = Path(tmp)
        extract_archive(archive, root)
        man = load_manifest(root)
        files = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        declared: list[PluginSlotEntry] = []
        for kind, entries in (("exclusive", man.exclusive), ("chain", man.chain)):
            for slot in entries:
                declared.append(
                    {
                        "id": slot.id,
                        "kind": kind,
                        "entry": slot.entry,
                        "priority": slot.priority,
                    }
                )
        preview: dict[str, object] = {
            "plugin_id": man.plugin_id,
            "version": man.version,
            "format": man.format,
            "slots": man.slots_summary(),
            "declared": declared,
            "files": files[:200],
        }
        if man.description:
            preview["description"] = man.description
        return preview
