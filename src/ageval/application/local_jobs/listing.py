"""On-disk jobs table: suite rows plus unclaimed single Attempts.

Public entry points for ``ageval jobs list``, ``GET /api/jobs``, and the Viewer
forwarding layer. Scanning lives in ``scanning.py``, row assembly in
``aggregation.py``, and CLI hints + pagination in ``display.py``.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from ageval.application.local_jobs.aggregation import (
    build_in_progress_suite_job,
    build_job_task_detail,
    build_single_job,
    build_suite_job_detail,
    indexed_single_job_row,
    indexed_suite_row,
)
from ageval.application.local_jobs.display import (
    DEFAULT_TASK_PAGE_SIZE,
    MAX_TASK_PAGE_SIZE,
    commands_for,
    paginate_job_tasks,
)
from ageval.application.local_jobs.scanning import (
    AttemptClock,
    TaskTiming,
    environment_from_overlay,
    evidence_index,
    job_overlay_mapping,
    load_progress,
    load_summary,
    suite_metrics_projector,
    suite_root,
)
from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.evidence.index import (
    DEFAULT_JOB_PAGE_SIZE,
    DEFAULT_WARM_RECONCILE_TTL_SECONDS,
    MAX_JOB_PAGE_SIZE,
    IndexedAttempt,
    IndexedSuite,
)
from ageval.evidence.locators import safe_id_segment

__all__ = [
    "AttemptClock",
    "DEFAULT_JOB_PAGE_SIZE",
    "DEFAULT_TASK_PAGE_SIZE",
    "MAX_JOB_PAGE_SIZE",
    "MAX_TASK_PAGE_SIZE",
    "TaskTiming",
    "commands_for",
    "get_job",
    "get_job_task",
    "job_overlay_mapping",
    "list_jobs",
    "paginate_job_tasks",
]


def _suite_needs_attempt_fallback(suite: IndexedSuite) -> bool:
    if not suite.has_summary or not suite.first_run_id:
        return False
    overlay = suite.job_overlay
    if environment_from_overlay(overlay):
        return False
    profiles = overlay.get("agent_profiles") if isinstance(overlay, dict) else None
    return not (isinstance(profiles, dict) and bool(profiles))


def list_jobs(
    dataset_root: Path | str,
    *,
    include_chart_refs: bool = False,
    page: int | None = None,
    page_size: int = DEFAULT_JOB_PAGE_SIZE,
    kind: str | None = None,
    source: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    q: str | None = None,
    sort: str | None = None,
    direction: str | None = None,
    include_facets: bool = False,
    async_sync: bool = False,
) -> dict[str, Any]:
    root = Path(dataset_root).expanduser().resolve(strict=False)
    man = None
    with contextlib.suppress(ConfigError):
        man = load_dataset_manifest(root)
    index = evidence_index(root)
    if async_sync:
        sync_outcome = index.sync(
            manifest=man,
            metrics_projector=suite_metrics_projector,
            defer_trajectory_usage=True,
            warm_ttl_seconds=DEFAULT_WARM_RECONCILE_TTL_SECONDS,
            stale_while_revalidate=True,
        )
    else:
        sync_outcome = index.sync(manifest=man, metrics_projector=suite_metrics_projector)

    query_result = index.query_jobs(
        sync=False,
        page=page,
        page_size=page_size,
        kind=kind,
        source=source,
        agent=agent,
        model=model,
        q=q,
        sort=sort,
        direction=direction,
        include_task_refs=include_chart_refs,
        include_facets=include_facets or page is not None,
    )

    fallback_ids = [
        row.first_run_id
        for row in query_result.rows
        if isinstance(row, IndexedSuite)
        and row.first_run_id is not None
        and _suite_needs_attempt_fallback(row)
    ]
    attempt_cache: dict[str, IndexedAttempt] | None = (
        index.get_attempts_by_ids(fallback_ids, reconcile=False) if fallback_ids else {}
    )

    items: list[dict[str, object]] = []
    for row in query_result.rows:
        if isinstance(row, IndexedSuite):
            items.append(
                indexed_suite_row(
                    row,
                    dataset_root=root,
                    index=index,
                    reconcile_fallback=False,
                    include_task_refs=include_chart_refs,
                    attempt_cache=attempt_cache,
                )
            )
        else:
            items.append(indexed_single_job_row(row, dataset_root=root))

    dataset_id = man.dataset_id if man is not None else None
    version = man.version if man is not None else None
    if dataset_id is None:
        from ageval.harbor.layout import open_harbor_root

        with contextlib.suppress(ConfigError):
            opened = open_harbor_root(root)
            dataset_id = opened.manifest.dataset_id
            version = opened.manifest.version

    payload: dict[str, Any] = {
        "ok": True,
        "dataset_id": dataset_id,
        "version": version,
        "root": str(root),
        "items": items,
        "count": len(items),
        "commands": commands_for(root),
    }
    if include_facets or page is not None:
        payload["total"] = query_result.total
        payload["finished_count"] = query_result.finished_suites
        payload["facets"] = query_result.facets.to_dict()
    if page is not None:
        payload["page"] = query_result.page
        payload["page_size"] = query_result.page_size
    if sync_outcome.indexing:
        payload["indexing"] = True
    return payload


def get_job(
    dataset_root: Path | str,
    job_id: str,
    *,
    page: int | None = None,
    page_size: int = DEFAULT_TASK_PAGE_SIZE,
    reason: str = "",
    sort: str | None = None,
    direction: str | None = None,
) -> dict[str, Any]:
    def finish(payload: dict[str, Any]) -> dict[str, Any]:
        if page is None:
            return payload
        return paginate_job_tasks(
            payload,
            page=page,
            page_size=page_size,
            reason=reason,
            sort=sort,
            direction=direction,
        )

    root = Path(dataset_root).expanduser().resolve(strict=False)
    job_id = safe_id_segment(job_id, field="job_id")
    suite_dir = suite_root(root) / job_id
    # Confine suite dir under dataset root
    suite_resolved = suite_dir.resolve(strict=False)
    try:
        suite_resolved.relative_to(root)
    except ValueError as exc:
        raise ConfigError(
            "invalid_package",
            "job path escapes dataset sandbox",
            location=job_id,
        ) from exc
    summary_path = suite_dir / "summary.json"
    if not summary_path.is_file():
        progress = load_progress(suite_dir)
        if progress is not None:
            return finish(build_in_progress_suite_job(root, suite_dir=suite_dir, progress=progress))
        return finish(build_single_job(root, job_id))
    summary = load_summary(summary_path)
    progress = load_progress(suite_dir)
    return finish(
        build_suite_job_detail(
            root,
            suite_dir=suite_dir,
            summary=summary,
            progress=progress,
            include_previous_stamps=page is None,
        )
    )


def get_job_task(dataset_root: Path | str, job_id: str, task_id: str) -> dict[str, Any]:
    task_id = safe_id_segment(task_id, field="task_id")
    job_payload = get_job(dataset_root, job_id)
    root = Path(dataset_root).expanduser().resolve(strict=False)
    return build_job_task_detail(root, job_id=job_id, task_id=task_id, job_payload=job_payload)
