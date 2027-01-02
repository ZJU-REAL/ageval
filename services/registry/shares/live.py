"""Live snapshot share member extraction, blob storage, GC, and file reads."""

from __future__ import annotations

import gzip
import hashlib
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from services.registry.content.blob_io import BlobStoreProtocol, read_blob
from services.registry.content.files import (
    MAX_FILE_BYTES,
    FilePayload,
    PackagePathError,
    file_payload,
    normalize_package_path,
)
from services.registry.errors import RegistryAppError
from services.registry.shares.protocol import ShareStoreProtocol
from services.registry.shares.rows import SnapshotShareFileRow, SnapshotShareRow
from services.registry.shares.summary import (
    LiveFileItem,
    SnapshotFilesPayload,
    summary_object,
)

from ageval.evidence.locators import run_locator, suite_run_locator
from ageval.registry.share_snapshot import (
    LIVE_SHARE_SIDECAR,
    SHARE_BLOB_PREFIX,
    ShareArchiveTooLarge,
    iter_archive_files,
    scrub_member_bytes,
    text_has_plaintext_secret,
)


@dataclass
class LiveMember:
    path: str
    digest: str
    size: int
    spool: Path


def safe_member_path(name: str) -> str:
    try:
        return normalize_package_path(name)
    except PackagePathError as exc:
        raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _append_live_member(
    members: list[LiveMember],
    seen: set[str],
    work: Path,
    name: str,
    raw: bytes,
    *,
    total: int,
    max_upload: int,
) -> int:
    if not name or Path(name).name == LIVE_SHARE_SIDECAR:
        return 0
    path = safe_member_path(name)
    if path in seen:
        return 0
    seen.add(path)
    data = scrub_member_bytes(path, raw)
    if text_has_plaintext_secret(data):
        raise RegistryAppError(
            "secret_scan_failed",
            "snapshot contains a plaintext secret",
            http_status=400,
        )
    size = len(data)
    if total + size > max_upload:
        raise RegistryAppError(
            "payload_too_large",
            f"max {max_upload} bytes",
            http_status=413,
        )
    spool = work / str(len(members))
    spool.write_bytes(data)
    members.append(
        LiveMember(
            path=path,
            digest=sha256_bytes(data),
            size=size,
            spool=spool,
        )
    )
    return size


def extract_live_members(archive: Path, *, max_upload: int) -> list[LiveMember]:
    work = Path(tempfile.mkdtemp(prefix="ageval-live-"))
    members: list[LiveMember] = []
    seen: set[str] = set()
    total = 0
    ok = False
    try:
        try:
            for name, raw in iter_archive_files(archive, max_total=max_upload):
                total += _append_live_member(
                    members,
                    seen,
                    work,
                    name,
                    raw,
                    total=total,
                    max_upload=max_upload,
                )
        except ShareArchiveTooLarge as exc:
            raise RegistryAppError(
                "payload_too_large",
                f"max {max_upload} bytes",
                http_status=413,
            ) from exc
        except (OSError, tarfile.TarError, gzip.BadGzipFile, EOFError) as exc:
            raise RegistryAppError(
                "invalid_request",
                "snapshot archive is unreadable",
                http_status=400,
            ) from exc
        ok = True
        return members
    finally:
        if not ok:
            shutil.rmtree(work, ignore_errors=True)


def summary_from_live_members(
    summary: dict[str, object],
    members: list[LiveMember],
    *,
    suite_run_id: str,
) -> dict[str, object]:
    member_name = f"{suite_run_locator(suite_run_id)}/summary.json"
    for item in members:
        if item.path != member_name:
            continue
        return summary_object(item.spool.read_bytes())
    return summary


def put_live_members(
    shares: ShareStoreProtocol,
    blobs: BlobStoreProtocol,
    token: str,
    members: list[LiveMember],
) -> None:
    for item in members:
        blobs.put_if_absent(item.digest, item.spool, prefix=SHARE_BLOB_PREFIX)
        shares.upsert_snapshot_share_file(
            SnapshotShareFileRow(
                token=token,
                path=item.path,
                blob_digest=item.digest,
                size=item.size,
            )
        )


def gc_share_blob(shares: ShareStoreProtocol, blobs: BlobStoreProtocol, digest: str) -> None:
    if not digest:
        return
    if shares.count_snapshot_share_blob_refs(digest):
        return
    if shares.count_snapshot_share_file_blob_refs(digest):
        return
    blobs.delete(digest, prefix=SHARE_BLOB_PREFIX)


def discard_live_members(
    shares: ShareStoreProtocol,
    blobs: BlobStoreProtocol,
    token: str,
    members: list[LiveMember],
) -> None:
    shares.delete_snapshot_share_files(token)
    for digest in dict.fromkeys(item.digest for item in members):
        gc_share_blob(shares, blobs, digest)


def clear_member_spools(members: list[LiveMember]) -> None:
    if not members:
        return
    shutil.rmtree(members[0].spool.parent, ignore_errors=True)


def _add_live_item(
    items: list[LiveFileItem],
    seen: set[str],
    path: str,
    kind: str,
    size: int,
) -> None:
    if path in seen:
        return
    seen.add(path)
    items.append({"path": path, "type": kind, "size": size})


def list_live_files(
    shares: ShareStoreProtocol, row: SnapshotShareRow, run_id: str
) -> SnapshotFilesPayload:
    prefix = run_locator(run_id)
    items: list[LiveFileItem] = []
    seen: set[str] = set()
    for record in shares.list_snapshot_share_files(row.token):
        path = record.path
        if path != prefix and not path.startswith(prefix + "/"):
            continue
        _add_live_item(items, seen, path, "file", record.size)
        if not path.startswith(prefix + "/"):
            continue
        acc = prefix
        _add_live_item(items, seen, acc, "dir", 0)
        for part in path[len(prefix) + 1 :].split("/")[:-1]:
            acc = f"{acc}/{part}"
            _add_live_item(items, seen, acc, "dir", 0)
    items.sort(key=lambda item: item["path"])
    return {
        "run_id": run_id,
        "dataset_id": row.dataset_id,
        "digest": row.blob_digest,
        "items": items,
    }


def preview_bytes(data: bytes) -> tuple[bytes, int, bool]:
    size = len(data)
    if size <= MAX_FILE_BYTES:
        return data, size, False
    chunk = data[:MAX_FILE_BYTES]
    for drop in range(0, min(4, len(chunk))):
        piece = chunk if drop == 0 else chunk[:-drop]
        try:
            piece.decode("utf-8")
        except UnicodeDecodeError:
            continue
        chunk = piece
        break
    return chunk, size, True


def read_live_file(
    shares: ShareStoreProtocol,
    blobs: BlobStoreProtocol,
    row: SnapshotShareRow,
    safe_path: str,
) -> FilePayload:
    found = shares.get_snapshot_share_file(row.token, safe_path)
    if found is None:
        raise RegistryAppError("not_found", f"file not found: {safe_path}", http_status=404)
    blob = read_blob(blobs, found.blob_digest, prefix=SHARE_BLOB_PREFIX)
    if blob is None:
        raise RegistryAppError("not_found", f"file not found: {safe_path}", http_status=404)
    data, size, truncated = preview_bytes(blob)
    return file_payload(safe_path, data, size=size, truncated=truncated)
