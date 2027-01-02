"""Attempt + suite result upload / list / share / delete façade."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.content.blob_io import BlobStoreProtocol
from services.registry.content.files import FilePayload
from services.registry.inbox.protocol import InboxStoreProtocol
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.results import agent_attach, query, shares, upload
from services.registry.results.dto import (
    AttemptFilesPayload,
    DeleteAttemptPayload,
    DetachAgentPayload,
    OkPayload,
    ShareListPayload,
    SharePayload,
)
from services.registry.results.protocol import ResultStoreProtocol
from services.registry.results.rows import AttemptResultRow, SuiteResultRow


class ResultService:
    def __init__(
        self,
        results: ResultStoreProtocol,
        packages: PackageStoreProtocol,
        orgs: OrgStoreProtocol,
        inbox: InboxStoreProtocol,
        blobs: BlobStoreProtocol,
        access: AccessPolicy,
        *,
        max_upload: int,
    ) -> None:
        self.results = results
        self.packages = packages
        self.orgs = orgs
        self.inbox = inbox
        self.blobs = blobs
        self.access = access
        self.max_upload = max_upload

    def get_attempt(self, run_id: str) -> AttemptResultRow | None:
        return self.results.get_attempt(run_id)

    def get_suite(self, suite_run_id: str) -> SuiteResultRow | None:
        return self.results.get_suite(suite_run_id)

    def can_manage(self, result_kind: str, result_id: str, auth: TokenInfo) -> bool:
        return self.access.can_manage_result(result_kind, result_id, auth, for_read=False)

    def upload_attempt(
        self, *, meta: Mapping[str, object], archive: Path, auth: TokenInfo
    ) -> dict[str, Any]:
        return upload.upload_attempt(
            self.results,
            self.blobs,
            meta=meta,
            archive=archive,
            auth=auth,
            max_upload=self.max_upload,
        )

    def upload_suite(
        self, *, meta: Mapping[str, object], archive: Path, auth: TokenInfo
    ) -> dict[str, Any]:
        return upload.upload_suite(
            self.results,
            self.packages,
            self.blobs,
            self.access,
            meta=meta,
            archive=archive,
            auth=auth,
            max_upload=self.max_upload,
        )

    def append_suite_slot(
        self, *, suite_run_id: str, body: Mapping[str, object], auth: TokenInfo
    ) -> dict[str, Any]:
        return upload.append_suite_slot(
            self.results,
            self.packages,
            self.blobs,
            self.access,
            suite_run_id=suite_run_id,
            body=body,
            auth=auth,
        )

    def list_attempts(
        self,
        *,
        auth: TokenInfo,
        dataset_id: str | None,
        task_id: str | None = None,
        standalone: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        return query.list_attempts(
            self.results,
            self.access,
            auth=auth,
            dataset_id=dataset_id,
            task_id=task_id,
            standalone=standalone,
        )

    def serve_attempt_meta(self, *, run_id: str, auth: TokenInfo) -> dict[str, Any]:
        return query.serve_attempt_meta(self.results, self.access, run_id=run_id, auth=auth)

    def serve_attempt_content(
        self, *, run_id: str, auth: TokenInfo
    ) -> tuple[Any, int, AttemptResultRow]:
        return query.serve_attempt_content(
            self.results, self.blobs, self.access, run_id=run_id, auth=auth
        )

    def list_attempt_files(self, *, run_id: str, auth: TokenInfo) -> AttemptFilesPayload:
        return query.list_attempt_files(
            self.results, self.blobs, self.access, run_id=run_id, auth=auth
        )

    def read_attempt_file(self, *, run_id: str, file_path: str, auth: TokenInfo) -> FilePayload:
        return query.read_attempt_file(
            self.results,
            self.blobs,
            self.access,
            run_id=run_id,
            file_path=file_path,
            auth=auth,
        )

    def list_suites(
        self,
        *,
        auth: TokenInfo,
        dataset_id: str | None,
        board: bool = False,
        uploaded_by: str | None = None,
        task_id: str | None = None,
        shared_org: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        return query.list_suites(
            self.results,
            self.packages,
            self.orgs,
            self.inbox,
            self.access,
            auth=auth,
            dataset_id=dataset_id,
            board=board,
            uploaded_by=uploaded_by,
            task_id=task_id,
            shared_org=shared_org,
            limit=limit,
            offset=offset,
        )

    def serve_suite_meta(self, *, suite_run_id: str, auth: TokenInfo) -> dict[str, Any]:
        return query.serve_suite_meta(
            self.results,
            self.packages,
            self.inbox,
            self.access,
            suite_run_id=suite_run_id,
            auth=auth,
        )

    def serve_suite_content(
        self, *, suite_run_id: str, auth: TokenInfo
    ) -> tuple[Any, int, SuiteResultRow]:
        return query.serve_suite_content(
            self.results, self.blobs, self.access, suite_run_id=suite_run_id, auth=auth
        )

    def attach_agent(
        self,
        *,
        suite_run_id: str,
        agent: str,
        auth: TokenInfo,
        role: str | None = None,
        grant_consent: bool | None = None,
        skip_owner_check: bool = False,
        canonical_model: str | None = None,
    ) -> dict[str, Any]:
        return agent_attach.attach_agent(
            self.results,
            self.packages,
            self.inbox,
            self.blobs,
            self.access,
            suite_run_id=suite_run_id,
            agent=agent,
            auth=auth,
            role=role,
            grant_consent=grant_consent,
            skip_owner_check=skip_owner_check,
            canonical_model=canonical_model,
        )

    def detach_agent_role(
        self,
        *,
        suite_run_id: str,
        package_id: str,
        role: str,
    ) -> DetachAgentPayload:
        return agent_attach.detach_agent_role(
            self.results,
            self.inbox,
            suite_run_id=suite_run_id,
            package_id=package_id,
            role=role,
        )

    def list_shares(self, *, result_kind: str, result_id: str, auth: TokenInfo) -> ShareListPayload:
        return shares.list_shares(
            self.results,
            self.access,
            result_kind=result_kind,
            result_id=result_id,
            auth=auth,
        )

    def add_share(
        self,
        *,
        result_kind: str,
        result_id: str,
        target_type: str,
        target_id: str,
        auth: TokenInfo,
    ) -> SharePayload:
        return shares.add_share(
            self.results,
            self.orgs,
            self.access,
            result_kind=result_kind,
            result_id=result_id,
            target_type=target_type,
            target_id=target_id,
            auth=auth,
        )

    def remove_share(
        self,
        *,
        result_kind: str,
        result_id: str,
        target_type: str,
        target_id: str,
        auth: TokenInfo,
    ) -> OkPayload:
        return shares.remove_share(
            self.results,
            self.access,
            result_kind=result_kind,
            result_id=result_id,
            target_type=target_type,
            target_id=target_id,
            auth=auth,
        )

    def delete_attempt(self, *, run_id: str, auth: TokenInfo) -> DeleteAttemptPayload:
        return query.delete_attempt(self.results, self.blobs, self.access, run_id=run_id, auth=auth)

    def delete_suite(
        self, *, suite_run_id: str, with_attempts: bool, auth: TokenInfo
    ) -> dict[str, Any]:
        return query.delete_suite(
            self.results,
            self.blobs,
            self.access,
            suite_run_id=suite_run_id,
            with_attempts=with_attempts,
            auth=auth,
        )

    def patch_attempt(self, *, run_id: str, visibility: str, auth: TokenInfo) -> dict[str, Any]:
        return query.patch_attempt(
            self.results,
            self.access,
            run_id=run_id,
            visibility=visibility,
            auth=auth,
        )

    def patch_suite(self, *, suite_run_id: str, visibility: str, auth: TokenInfo) -> dict[str, Any]:
        return query.patch_suite(
            self.results,
            self.access,
            suite_run_id=suite_run_id,
            visibility=visibility,
            auth=auth,
        )

    def mark_board_listed(self, *, suite_run_id: str) -> dict[str, Any]:
        return query.mark_board_listed(self.results, suite_run_id=suite_run_id)
