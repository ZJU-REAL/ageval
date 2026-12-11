"""Application use-case facade for Attempt + Suite result operations.

Focused implementations live in sibling modules:
- ``results_inspect``: local evidence/summary inspection and validation
- ``results_upload``: attempt/suite upload and suite-slot amendment
- ``results_query``: attempt/suite fetch, listing, and profile export
- ``results_shares``: ACL share/unshare and read-only / live snapshot shares
- ``results_admin``: agent attachment, inbox requests, deletion, visibility
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ageval.application.registry_ops import (
    results_admin,
    results_query,
    results_shares,
    results_upload,
)
from ageval.application.registry_ops.results_inspect import (
    AppendSlotResult,
    AttemptDownloadResult,
    ExportProfilesResult,
    ItemsListResult,
    RevokeSnapshotResult,
    ShareResultPayload,
    SnapshotStatusResult,
    SuiteListResult,
    UnshareResultPayload,
)


def _default_hub_url() -> str:
    return (os.environ.get("AGEVAL_HUB_URL") or "").strip()


class ResultsCommands:
    def __init__(self, client_factory: Any) -> None:
        self._client_factory = client_factory

    def upload_attempt_result(
        self,
        dataset_root: Path,
        *,
        run_id: str,
        public: bool = False,
        suite_run_id: str | None = None,
        registry_url: str | None = None,
        allow_existing: bool = False,
        replace: bool = False,
    ) -> dict[str, Any]:
        return results_upload.upload_attempt_result(
            self._client_factory,
            dataset_root,
            run_id=run_id,
            public=public,
            suite_run_id=suite_run_id,
            registry_url=registry_url,
            allow_existing=allow_existing,
            replace=replace,
        )

    def get_attempt_result(
        self,
        run_id: str,
        *,
        out_dir: Path,
        registry_url: str | None = None,
    ) -> AttemptDownloadResult:
        return results_query.get_attempt_result(
            self._client_factory,
            run_id,
            out_dir=out_dir,
            registry_url=registry_url,
        )

    def list_attempt_results(
        self,
        *,
        dataset_id: str | None = None,
        registry_url: str | None = None,
    ) -> ItemsListResult:
        return results_query.list_attempt_results(
            self._client_factory,
            dataset_id=dataset_id,
            registry_url=registry_url,
        )

    def upload_suite_result(
        self,
        dataset_root: Path | str,
        *,
        suite_run_id: str,
        public: bool = False,
        agent_label: str = "",
        model_label: str = "",
        with_attempts: bool = False,
        registry_url: str | None = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        return results_upload.upload_suite_result(
            self._client_factory,
            dataset_root,
            suite_run_id=suite_run_id,
            public=public,
            agent_label=agent_label,
            model_label=model_label,
            with_attempts=with_attempts,
            registry_url=registry_url,
            replace=replace,
            attempt_uploader=self.upload_attempt_result,
        )

    def append_suite_slot_result(
        self,
        dataset_root: Path | str,
        *,
        suite_run_id: str,
        task_id: str,
        run_id: str | None = None,
        attempt_index: int = 0,
        public: bool = False,
        with_attempts: bool = False,
        registry_url: str | None = None,
    ) -> AppendSlotResult:
        return results_upload.append_suite_slot_result(
            self._client_factory,
            dataset_root,
            suite_run_id=suite_run_id,
            task_id=task_id,
            run_id=run_id,
            attempt_index=attempt_index,
            public=public,
            with_attempts=with_attempts,
            registry_url=registry_url,
            attempt_uploader=self.upload_attempt_result,
        )

    def get_suite_result(
        self,
        suite_run_id: str,
        *,
        out_dir: Path | None = None,
        local: Path | str | None = None,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_query.get_suite_result(
            self._client_factory,
            suite_run_id,
            out_dir=out_dir,
            local=local,
            registry_url=registry_url,
        )

    def export_suite_profiles(
        self,
        suite_run_id: str,
        *,
        out: Path,
        local: Path | str | None = None,
        registry_url: str | None = None,
    ) -> ExportProfilesResult:
        return results_query.export_suite_profiles(
            self._client_factory,
            suite_run_id,
            out=out,
            local=local,
            registry_url=registry_url,
        )

    def list_suite_results(
        self,
        *,
        dataset_id: str | None = None,
        local: Path | str | None = None,
        registry_url: str | None = None,
    ) -> SuiteListResult:
        return results_query.list_suite_results(
            self._client_factory,
            dataset_id=dataset_id,
            local=local,
            registry_url=registry_url,
        )

    def attach_suite_agent(
        self,
        *,
        suite_run_id: str,
        agent: str,
        role: str | None = None,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_admin.attach_suite_agent(
            self._client_factory,
            suite_run_id=suite_run_id,
            agent=agent,
            role=role,
            registry_url=registry_url,
        )

    def apply_request(
        self,
        *,
        kind: str,
        suite_run_id: str,
        agent: str | None = None,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_admin.apply_request(
            self._client_factory,
            kind=kind,
            suite_run_id=suite_run_id,
            agent=agent,
            registry_url=registry_url,
        )

    def list_inbox(self, *, registry_url: str | None = None) -> ItemsListResult:
        return results_admin.list_inbox(
            self._client_factory,
            registry_url=registry_url,
        )

    def decide_requests(
        self,
        *,
        ids: list[str],
        action: str,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_admin.decide_requests(
            self._client_factory,
            ids=ids,
            action=action,
            registry_url=registry_url,
        )

    def share_result(
        self,
        *,
        result_kind: str,
        result_id: str,
        share_orgs: list[str] | None = None,
        share_users: list[str] | None = None,
        registry_url: str | None = None,
    ) -> ShareResultPayload:
        return results_shares.share_result(
            self._client_factory,
            result_kind=result_kind,
            result_id=result_id,
            share_orgs=share_orgs,
            share_users=share_users,
            registry_url=registry_url,
        )

    def unshare_result(
        self,
        *,
        result_kind: str,
        result_id: str,
        share_orgs: list[str] | None = None,
        share_users: list[str] | None = None,
        registry_url: str | None = None,
    ) -> UnshareResultPayload:
        return results_shares.unshare_result(
            self._client_factory,
            result_kind=result_kind,
            result_id=result_id,
            share_orgs=share_orgs,
            share_users=share_users,
            registry_url=registry_url,
        )

    def share_snapshot(
        self,
        dataset_root: Path | str,
        *,
        suite_run_id: str,
        run_id: str | None = None,
        hub_url: str | None = None,
        registry_url: str | None = None,
        live: bool = False,
    ) -> dict[str, Any]:
        return results_shares.share_snapshot(
            self._client_factory,
            dataset_root,
            suite_run_id=suite_run_id,
            run_id=run_id,
            hub_url=hub_url,
            default_hub_url=_default_hub_url(),
            registry_url=registry_url,
            live=live,
        )

    def sync_snapshot(
        self,
        dataset_root: Path | str,
        *,
        suite_run_id: str,
        include_files: bool = True,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_shares.sync_snapshot(
            self._client_factory,
            dataset_root,
            suite_run_id=suite_run_id,
            include_files=include_files,
            registry_url=registry_url,
        )

    def snapshot_status(
        self,
        dataset_root: Path | str,
        *,
        suite_run_id: str,
        run_id: str | None = None,
        registry_url: str | None = None,
    ) -> SnapshotStatusResult:
        return results_shares.snapshot_status(
            self._client_factory,
            dataset_root,
            suite_run_id=suite_run_id,
            run_id=run_id,
            default_hub_url=_default_hub_url(),
            registry_url=registry_url,
        )

    def revoke_snapshot(
        self,
        token_or_url: str,
        *,
        registry_url: str | None = None,
    ) -> RevokeSnapshotResult:
        return results_shares.revoke_snapshot(
            self._client_factory,
            token_or_url,
            registry_url=registry_url,
        )

    def delete_result(
        self,
        *,
        result_kind: str,
        result_id: str,
        with_attempts: bool = False,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_admin.delete_result(
            self._client_factory,
            result_kind=result_kind,
            result_id=result_id,
            with_attempts=with_attempts,
            registry_url=registry_url,
        )

    def set_result_visibility(
        self,
        *,
        result_kind: str,
        result_id: str,
        visibility: str,
        registry_url: str | None = None,
    ) -> dict[str, Any]:
        return results_admin.set_result_visibility(
            self._client_factory,
            result_kind=result_kind,
            result_id=result_id,
            visibility=visibility,
            registry_url=registry_url,
        )
