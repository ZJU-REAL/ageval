"""Package publish / list / serve / delete / patch façade."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.content.blob_io import BlobStoreProtocol
from services.registry.content.files import FilePayload
from services.registry.errors import RegistryAppError
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages import artifacts, catalog, git_source, publish
from services.registry.packages.builtin_agents import (
    builtin_list_files as builtin_agent_list_files,
)
from services.registry.packages.builtin_agents import (
    builtin_read_file as builtin_agent_read_file,
)
from services.registry.packages.builtin_plugins import (
    builtin_list_files as builtin_plugin_list_files,
)
from services.registry.packages.builtin_plugins import (
    builtin_read_file as builtin_plugin_read_file,
)
from services.registry.packages.dto import (
    DeleteReleaseResult,
    FavoriteResult,
    PackageFilesResult,
    PackageTasksResult,
    package_kind_for_media_type,
    release_to_dict,
    source_to_dict,
)
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.packages.rows import ReleaseRow, SourceRow
from services.registry.paging import page_slice


class PackageService:
    def __init__(
        self,
        packages: PackageStoreProtocol,
        orgs: OrgStoreProtocol,
        blobs: BlobStoreProtocol,
        access: AccessPolicy,
        *,
        max_upload: int,
    ) -> None:
        self.packages = packages
        self.orgs = orgs
        self.blobs = blobs
        self.access = access
        self.max_upload = max_upload

    def get(self, dataset_id: str, version: str) -> ReleaseRow | None:
        return self.packages.get_by_version(dataset_id, version)

    def can_manage(self, row: ReleaseRow, auth: TokenInfo) -> bool:
        return self.access.can_manage_package(row, auth)

    def register_source(self, *, body: Mapping[str, object], auth: TokenInfo) -> dict[str, Any]:
        return git_source.register_source(
            self.packages, self.orgs, self.blobs, body=body, auth=auth
        )

    def check_source_health(self, *, dataset_id: str, version: str) -> dict[str, Any]:
        return git_source.check_source_health(self.packages, dataset_id=dataset_id, version=version)

    def publish(
        self, *, meta: Mapping[str, object], archive: Path, auth: TokenInfo
    ) -> dict[str, Any]:
        return publish.publish_release(
            self.packages,
            self.orgs,
            self.blobs,
            self.access,
            meta=meta,
            archive=archive,
            auth=auth,
            max_upload=self.max_upload,
        )

    def upsert_draft(
        self, *, meta: Mapping[str, object], archive: Path, auth: TokenInfo
    ) -> dict[str, Any]:
        return publish.upsert_draft(
            self.packages,
            self.orgs,
            self.blobs,
            self.access,
            meta=meta,
            archive=archive,
            auth=auth,
            max_upload=self.max_upload,
        )

    def release_draft(
        self,
        *,
        dataset_id: str,
        auth: TokenInfo,
        visibility: str | None = None,
        replace: bool = False,
        version: str | None = None,
    ) -> dict[str, Any]:
        return publish.release_draft(
            self.packages,
            self.orgs,
            self.blobs,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            visibility=visibility,
            replace=replace,
            version=version,
        )

    def delete_release(
        self, *, dataset_id: str, version: str, auth: TokenInfo
    ) -> DeleteReleaseResult:
        return publish.delete_release(
            self.packages,
            self.blobs,
            self.access,
            dataset_id=dataset_id,
            version=version,
            auth=auth,
        )

    def patch_visibility(
        self, *, dataset_id: str, version: str, visibility: str, auth: TokenInfo
    ) -> dict[str, Any]:
        return publish.patch_visibility(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            version=version,
            visibility=visibility,
            auth=auth,
        )

    def list_packages(
        self,
        *,
        auth: TokenInfo,
        prefix: str | None,
        visibility: str | None,
        version: str | None,
        package_kind: str | None,
        mine: bool = False,
        favorited: bool = False,
        orgs: bool = False,
    ) -> dict[str, Any]:
        return catalog.list_packages(
            self.packages,
            self.orgs,
            self.access,
            auth=auth,
            prefix=prefix,
            visibility=visibility,
            version=version,
            package_kind=package_kind,
            mine=mine,
            favorited=favorited,
            orgs=orgs,
        )

    def list_versions(
        self,
        *,
        dataset_id: str,
        auth: TokenInfo,
        package_kind: str | None = None,
    ) -> dict[str, Any]:
        return catalog.list_versions(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            package_kind=package_kind,
        )

    def serve_meta(
        self,
        *,
        dataset_id: str,
        version: str | None,
        package_digest: str | None,
        auth: TokenInfo,
        package_kind: str | None = None,
    ) -> dict[str, Any]:
        kind = catalog.overlay_kind(dataset_id, package_kind)
        if kind is not None:
            if package_digest:
                raise RegistryAppError("not_found", f"builtin {kind} has no blob", http_status=404)
            if version:
                raise RegistryAppError(
                    "not_found", f"builtin {kind} has no version", http_status=404
                )
            return catalog.builtin_item(dataset_id, kind)
        try:
            row = catalog.visible_release(
                self.packages,
                self.access,
                dataset_id=dataset_id,
                auth=auth,
                package_digest=package_digest,
                version=version,
            )
        except RegistryAppError:
            if version:
                source = self.packages.get_source(dataset_id, version)
                if source is not None and (
                    source.visibility == "public"
                    or (auth.user_id and source.uploaded_by == auth.user_id)
                ):
                    payload = catalog.with_download_count(
                        self.packages, source_to_dict(source), auth
                    )
                    label = self.packages.get_package_display_name(dataset_id)
                    if label:
                        payload["display_name"] = label
                    catalog.apply_icons(self.packages, [payload])
                    catalog.attach_task_counts(self.packages, [payload])
                    description_value = self.packages.get_package_description(dataset_id)
                    if description_value:
                        payload["description"] = description_value
                    return payload
            raise
        payload = catalog.with_download_count(self.packages, release_to_dict(row), auth)
        source = self.packages.get_source(dataset_id, row.version)
        if source is not None:
            payload.update(
                {
                    "git_url": source.git_url,
                    "commit": source.commit,
                    "eval_digest": source.eval_digest,
                    "subdir": source.subdir,
                    "source_available": source.source_available,
                }
            )
        label = self.packages.get_package_display_name(dataset_id)
        if label:
            payload["display_name"] = label
        catalog.apply_icons(self.packages, [payload])
        description_value = catalog.effective_description(
            self.packages, dataset_id, str(row.package_digest)
        )
        if description_value:
            payload["description"] = description_value
        try:
            kind = package_kind_for_media_type(row.media_type)
        except ValueError as exc:
            raise RegistryAppError("invalid_format", str(exc), http_status=400) from exc
        payload["package_kind"] = kind
        artifacts.attach_package_preview(self.blobs, payload, row, kind)
        return payload

    def serve_content(
        self,
        *,
        dataset_id: str,
        package_digest: str,
        auth: TokenInfo,
    ) -> tuple[Any, int, ReleaseRow]:
        row = catalog.visible_release(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            package_digest=package_digest,
        )
        size = self.blobs.size(row.blob_digest, prefix="packages")
        fh = self.blobs.open(row.blob_digest, prefix="packages")
        if fh is None or size is None:
            raise RegistryAppError("not_found", "blob missing", http_status=404)
        self.packages.increment_package_download(row.dataset_id)
        return fh, int(size), row

    def list_files(
        self,
        *,
        dataset_id: str,
        auth: TokenInfo,
        package_digest: str | None = None,
        version: str | None = None,
        package_kind: str | None = None,
    ) -> PackageFilesResult | dict[str, Any]:
        kind = catalog.overlay_kind(dataset_id, package_kind)
        if kind == "plugin":
            return builtin_plugin_list_files(dataset_id)
        if kind == "agent":
            return builtin_agent_list_files(dataset_id)
        row = catalog.visible_release(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            package_digest=package_digest,
            version=version,
        )
        return artifacts.list_archive_files(self.blobs, row)

    def list_tasks(
        self,
        *,
        dataset_id: str,
        auth: TokenInfo,
        package_digest: str | None = None,
        version: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        q: str | None = None,
    ) -> PackageTasksResult:
        try:
            row = catalog.visible_release(
                self.packages,
                self.access,
                dataset_id=dataset_id,
                auth=auth,
                package_digest=package_digest,
                version=version,
            )
        except RegistryAppError:
            if version and not package_digest:
                source = self.packages.get_source(dataset_id, version)
                if source is not None and (
                    source.visibility == "public"
                    or AccessPolicy.is_admin(auth.scopes)
                    or bool(auth.user_id and source.uploaded_by == auth.user_id)
                    or (
                        auth.user_id is not None
                        and source.org_id is not None
                        and bool(source.org_id)
                        and self.orgs.membership(source.org_id, auth.user_id) is not None
                    )
                ):
                    return self._finish_list_tasks(
                        dataset_id=source.dataset_id,
                        digest="",
                        version=source.version,
                        tasks=self._source_task_rows(source),
                        has_shared=False,
                        overlay_prefixes=[],
                        auth=auth,
                        limit=limit,
                        offset=offset,
                        q=q,
                    )
            raise
        summary = self.packages.get_package_task_summary(row.package_digest)
        if summary is None:
            summary = artifacts.backfill_task_summary(
                self.packages, self.blobs, row.package_digest, row.blob_digest
            )
        tasks, has_shared, overlay_prefixes = summary
        return self._finish_list_tasks(
            dataset_id=row.dataset_id,
            digest=row.package_digest,
            version=row.version,
            tasks=tasks,
            has_shared=has_shared,
            overlay_prefixes=overlay_prefixes,
            auth=auth,
            limit=limit,
            offset=offset,
            q=q,
        )

    @staticmethod
    def _source_task_rows(source: SourceRow) -> list[Any]:
        try:
            raw_ids = json.loads(source.tasks_json)
        except (TypeError, json.JSONDecodeError):
            raw_ids = []
        task_ids = sorted(
            {str(item).strip() for item in raw_ids if str(item).strip()}
            if isinstance(raw_ids, list)
            else set()
        )
        return [{"task_id": task_id, "has_readme": False} for task_id in task_ids]

    def _finish_list_tasks(
        self,
        *,
        dataset_id: str,
        digest: str,
        version: str,
        tasks: list[Any],
        has_shared: bool,
        overlay_prefixes: list[str],
        auth: TokenInfo,
        limit: int | None,
        offset: int,
        q: str | None,
    ) -> PackageTasksResult:
        needle = (q or "").strip().casefold()
        if needle:
            tasks = [item for item in tasks if needle in str(item.get("task_id") or "").casefold()]
        page, total = page_slice(tasks, limit=limit, offset=offset)
        catalog.attach_task_job_stats(
            self.packages, self.access, page, dataset_id=dataset_id, auth=auth
        )
        return {
            "dataset_id": dataset_id,
            "digest": digest,
            "version": version,
            "items": page,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_shared": has_shared,
            "overlay_prefixes": overlay_prefixes,
        }

    def read_file(
        self,
        *,
        dataset_id: str,
        file_path: str,
        auth: TokenInfo,
        package_digest: str | None = None,
        version: str | None = None,
        package_kind: str | None = None,
    ) -> FilePayload:
        kind = catalog.overlay_kind(dataset_id, package_kind)
        if kind == "plugin":
            return builtin_plugin_read_file(dataset_id, file_path)
        if kind == "agent":
            return builtin_agent_read_file(dataset_id, file_path)
        row = catalog.visible_release(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            package_digest=package_digest,
            version=version,
        )
        return artifacts.read_archive_file(self.blobs, row, file_path)

    def patch_marketplace(
        self,
        *,
        dataset_id: str,
        auth: TokenInfo,
        display_name: object = None,
        icon_key: object = None,
        icon_github: object = None,
        description: object = None,
        has_display_name: bool = False,
        has_icon_key: bool = False,
        has_icon_github: bool = False,
        has_description: bool = False,
    ) -> dict[str, Any]:
        return catalog.patch_marketplace(
            self.packages,
            self.access,
            dataset_id=dataset_id,
            auth=auth,
            display_name=display_name,
            icon_key=icon_key,
            icon_github=icon_github,
            description=description,
            has_display_name=has_display_name,
            has_icon_key=has_icon_key,
            has_icon_github=has_icon_github,
            has_description=has_description,
        )

    def set_favorite(self, *, dataset_id: str, auth: TokenInfo, favorited: bool) -> FavoriteResult:
        return catalog.set_favorite(
            self.packages, self.access, dataset_id=dataset_id, auth=auth, favorited=favorited
        )
