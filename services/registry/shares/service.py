"""Suite snapshot shares: a static archive, or a live same-token patch.

Creates a capability URL. Does not write suite visibility, result_shares,
or board_listed. Live mode stores a mutable summary plus per-path objects
under the same ``shares/`` prefix. Static mode keeps one archive blob.
"""

from __future__ import annotations

import gzip
import io
import json
import secrets
import tarfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.registry.auth.tokens import TokenInfo
from services.registry.clock import now
from services.registry.content.blob_io import BlobStoreProtocol, read_blob, sha256_file
from services.registry.content.files import (
    MAX_FILE_BYTES,
    FilePayload,
    PackageFileNotFound,
    PackageFileTooLarge,
    PackagePathError,
    file_payload,
    get_or_build_index,
    normalize_package_path,
    read_member,
)
from services.registry.errors import RegistryAppError
from services.registry.shares import live
from services.registry.shares import summary as share_summary
from services.registry.shares.protocol import ShareStoreProtocol
from services.registry.shares.rows import SnapshotShareFileRow, SnapshotShareRow
from services.registry.shares.summary import (
    SHARE_MODE_LIVE,
    SHARE_MODE_STATIC,
    RevokeSharePayload,
    SnapshotAttemptPayload,
    SnapshotFilesPayload,
)

from ageval.evidence.locators import run_locator
from ageval.registry.share_snapshot import (
    SHARE_BLOB_PREFIX,
    archive_contains_snapshot_marker,
    snapshot_has_plaintext_secret,
)


class ShareService:
    def __init__(
        self, shares: ShareStoreProtocol, blobs: BlobStoreProtocol, *, max_upload: int
    ) -> None:
        self.shares = shares
        self.blobs = blobs
        self.max_upload = max_upload

    def create(
        self, *, meta: Mapping[str, object], archive: Path, auth: TokenInfo
    ) -> dict[str, Any]:
        if not auth.user_id:
            raise RegistryAppError(
                "unauthorized",
                "upload requires authenticated user identity",
                http_status=401,
            )
        mode = share_summary.validate_create_meta(meta)
        suite_run_id = share_summary.require_str(meta, "suite_run_id")
        dataset_id = share_summary.require_str(meta, "dataset_id")
        dataset_version = share_summary.require_str(meta, "dataset_version")
        blob_digest = share_summary.require_str(meta, "blob_digest")
        size_on_disk = archive.stat().st_size
        if size_on_disk > self.max_upload:
            raise RegistryAppError(
                "payload_too_large",
                f"max {self.max_upload} bytes",
                http_status=413,
            )
        raw_size = meta.get("size")
        if raw_size:
            if not isinstance(raw_size, int | float | str | bytes | bytearray):
                raise RegistryAppError(
                    "invalid_request", "size must be an integer", http_status=400
                )
            try:
                size = int(raw_size)
            except (TypeError, ValueError) as exc:
                raise RegistryAppError(
                    "invalid_request", "size must be an integer", http_status=400
                ) from exc
        else:
            size = size_on_disk
        if sha256_file(archive) != blob_digest or size != size_on_disk:
            raise RegistryAppError(
                "digest_mismatch",
                "blob digest or size mismatch",
                http_status=400,
            )
        if not archive_contains_snapshot_marker(archive):
            raise RegistryAppError(
                "invalid_request",
                "snapshot-share.json is required",
                http_status=400,
            )
        if snapshot_has_plaintext_secret(archive):
            raise RegistryAppError(
                "secret_scan_failed",
                "snapshot contains a plaintext secret",
                http_status=400,
            )
        summary = share_summary.summary_from_archive(
            archive,
            suite_run_id=suite_run_id,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
        )
        token = secrets.token_urlsafe(32)
        created = now()
        members: list[live.LiveMember] = []
        try:
            stored_size = size
            stored_digest = blob_digest
            if mode == SHARE_MODE_LIVE:
                members = live.extract_live_members(archive, max_upload=self.max_upload)
                stored_size = sum(item.size for item in members)
                summary = live.summary_from_live_members(
                    summary, members, suite_run_id=suite_run_id
                )
                share_summary.stamp_attempt_content(summary, {item.path for item in members})
                stored_digest = ""
            row = SnapshotShareRow(
                token=token,
                owner_user_id=auth.user_id,
                suite_run_id=suite_run_id,
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                blob_digest=stored_digest,
                size=stored_size,
                summary_json=json.dumps(summary, sort_keys=True),
                created_at=created,
                run_id=str(meta.get("run_id") or "").strip(),
                mode=mode,
                updated_at=created,
            )
            if mode == SHARE_MODE_STATIC:
                self.blobs.put_if_absent(blob_digest, archive, prefix=SHARE_BLOB_PREFIX)
            else:
                live.put_live_members(self.shares, self.blobs, token, members)
            try:
                self.shares.insert_snapshot_share(row)
            except ValueError as exc:
                if mode == SHARE_MODE_LIVE:
                    live.discard_live_members(self.shares, self.blobs, token, members)
                raise RegistryAppError(
                    "conflict",
                    "snapshot share token collision",
                    http_status=409,
                ) from exc
        finally:
            live.clear_member_spools(members)
        return share_summary.share_to_public_dict(row)

    def patch(
        self,
        token: str,
        *,
        meta: Mapping[str, object],
        archive: Path | None,
        auth: TokenInfo,
    ) -> dict[str, Any]:
        """Owner update of a live share. Static shares stay immutable."""
        row = self._require_owner(token, auth)
        if row.mode != SHARE_MODE_LIVE:
            raise RegistryAppError(
                "invalid_request",
                "static snapshot share cannot be patched",
                http_status=400,
            )
        incoming = share_summary.validate_patch_meta(meta)
        summary = share_summary.merged_summary(row, incoming)
        members: list[live.LiveMember] = []
        new_size = row.size
        existing: dict[str, SnapshotShareFileRow] = {}
        if archive is not None:
            if archive.stat().st_size > self.max_upload:
                raise RegistryAppError(
                    "payload_too_large",
                    f"max {self.max_upload} bytes",
                    http_status=413,
                )
            members = live.extract_live_members(archive, max_upload=self.max_upload)
            existing = {item.path: item for item in self.shares.list_snapshot_share_files(token)}
            for member in members:
                old = existing.get(member.path)
                new_size += member.size - (old.size if old is not None else 0)
            if new_size > self.max_upload:
                live.clear_member_spools(members)
                raise RegistryAppError(
                    "payload_too_large",
                    f"max {self.max_upload} bytes",
                    http_status=413,
                )
        try:
            if members:
                live.put_live_members(self.shares, self.blobs, token, members)
                for member in members:
                    old = existing.get(member.path)
                    if old is not None and old.blob_digest != member.digest:
                        live.gc_share_blob(self.shares, self.blobs, old.blob_digest)
            names = {item.path for item in self.shares.list_snapshot_share_files(token)}
            share_summary.stamp_attempt_content(summary, names)
            self.shares.update_snapshot_share(
                token,
                summary_json=json.dumps(summary, sort_keys=True),
                size=new_size,
                updated_at=now(),
            )
        finally:
            live.clear_member_spools(members)
        return share_summary.share_to_public_dict(self._require(token))

    def get(self, token: str) -> dict[str, Any]:
        return share_summary.share_to_public_dict(self._require(token))

    def find_owned(self, *, auth: TokenInfo, suite_run_id: str, run_id: str) -> dict[str, Any]:
        if not auth.user_id:
            raise RegistryAppError(
                "unauthorized",
                "authentication required",
                http_status=401,
            )
        row = self.shares.find_snapshot_share(
            owner_user_id=auth.user_id,
            suite_run_id=suite_run_id,
            run_id=run_id,
        )
        if row is None:
            return {"ok": True, "shared": False, "suite_run_id": suite_run_id, "run_id": run_id}
        payload = share_summary.share_to_public_dict(row)
        payload["ok"] = True
        payload["shared"] = True
        return payload

    def revoke(self, token: str, *, auth: TokenInfo) -> RevokeSharePayload:
        row = self._require_owner(token, auth)
        files = self.shares.list_snapshot_share_files(token)
        digests = [row.blob_digest, *(item.blob_digest for item in files)]
        self.shares.delete_snapshot_share_files(token)
        self.shares.delete_snapshot_share(token)
        for digest in dict.fromkeys(digests):
            live.gc_share_blob(self.shares, self.blobs, digest)
        return {"ok": True, "token": token}

    def attempt_meta(self, token: str, run_id: str) -> SnapshotAttemptPayload:
        row = self._require(token)
        summary = json.loads(row.summary_json)
        hit = share_summary.ref_for_run(summary, run_id)
        if hit is None and not self._run_has_files(row, run_id):
            raise RegistryAppError("not_found", "attempt not in snapshot", http_status=404)
        return {
            "run_id": run_id,
            "task_id": str((hit or {}).get("task_id") or ""),
            "dataset_id": row.dataset_id,
            "dataset_version": row.dataset_version,
            "suite_run_id": row.suite_run_id,
            "status": (hit or {}).get("status") or "",
            "score": (hit or {}).get("score"),
            "error": (hit or {}).get("error"),
            "limit": (hit or {}).get("limit"),
        }

    def list_attempt_files(self, token: str, run_id: str) -> SnapshotFilesPayload:
        row = self._require(token)
        self.attempt_meta(token, run_id)
        if row.mode == SHARE_MODE_LIVE:
            return live.list_live_files(self.shares, row, run_id)
        archive = self._archive_bytes(row)
        index = get_or_build_index(archive, package_digest=row.blob_digest)
        prefix = run_locator(run_id)
        items = [
            item
            for item in index.list_items()
            if item["path"] == prefix or str(item["path"]).startswith(prefix + "/")
        ]
        return {
            "run_id": run_id,
            "dataset_id": row.dataset_id,
            "digest": row.blob_digest,
            "items": items,
        }

    def read_attempt_file(self, token: str, run_id: str, file_path: str) -> FilePayload:
        row = self._require(token)
        try:
            safe_path = normalize_package_path(file_path)
        except PackagePathError as exc:
            raise RegistryAppError("invalid_path", str(exc), http_status=400) from exc
        prefix = run_locator(run_id)
        if safe_path != prefix and not safe_path.startswith(prefix + "/"):
            raise RegistryAppError("not_found", "file not found", http_status=404)
        if row.mode == SHARE_MODE_LIVE:
            return live.read_live_file(self.shares, self.blobs, row, safe_path)
        archive = self._archive_bytes(row)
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
                "file_too_large",
                str(exc),
                http_status=413,
            ) from exc
        return file_payload(safe_path, data, size=size, truncated=truncated)

    def _require(self, token: str) -> SnapshotShareRow:
        row = self.shares.get_snapshot_share(token)
        if row is None:
            raise RegistryAppError("not_found", "snapshot share not found", http_status=404)
        return row

    def _require_owner(self, token: str, auth: TokenInfo) -> SnapshotShareRow:
        row = self._require(token)
        if not auth.user_id or auth.user_id != row.owner_user_id:
            raise RegistryAppError(
                "forbidden",
                "snapshot share owner required",
                http_status=403,
            )
        return row

    def _archive_bytes(self, row: SnapshotShareRow) -> bytes:
        archive = read_blob(self.blobs, row.blob_digest, prefix=SHARE_BLOB_PREFIX)
        if archive is None:
            raise RegistryAppError("not_found", "blob missing", http_status=404)
        return archive

    def _run_has_files(self, row: SnapshotShareRow, run_id: str) -> bool:
        prefix = run_locator(run_id) + "/"
        if row.mode == SHARE_MODE_LIVE:
            return any(
                item.path.startswith(prefix)
                for item in self.shares.list_snapshot_share_files(row.token)
            )
        raw = self._archive_bytes(row)
        try:
            with (
                gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gz,
                tarfile.open(fileobj=gz, mode="r:") as tar,
            ):
                return any(
                    (info.name[2:] if info.name.startswith("./") else info.name).startswith(prefix)
                    for info in tar.getmembers()
                )
        except (OSError, tarfile.TarError, gzip.BadGzipFile, EOFError):
            return False
