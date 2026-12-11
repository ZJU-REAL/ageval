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
    in_progress_suite_row,
    job_row,
    single_job_row,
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
    iter_attempt_dirs,
    job_overlay_mapping,
    load_progress,
    load_summary,
    run_ids_from_summary,
    suite_root,
    suite_run_ids,
)
from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.evidence.locators import safe_id_segment

__all__ = [
    "AttemptClock",
    "DEFAULT_TASK_PAGE_SIZE",
    "MAX_TASK_PAGE_SIZE",
    "TaskTiming",
    "commands_for",
    "get_job",
    "get_job_task",
    "job_overlay_mapping",
    "list_jobs",
    "paginate_job_tasks",
]


def list_jobs(dataset_root: Path | str) -> dict[str, Any]:
    root = Path(dataset_root).expanduser().resolve(strict=False)
    suites = suite_root(root)
    man = None
    with contextlib.suppress(ConfigError):
        man = load_dataset_manifest(root)
    items: list[dict[str, Any]] = []
    claimed: set[str] = set()
    if suites.is_dir():
        for child in sorted(suites.iterdir(), key=lambda p: p.name, reverse=True):
            if not child.is_dir():
                continue
            summary_path = child / "summary.json"
            if summary_path.is_file():
                try:
                    summary = load_summary(summary_path)
                except ConfigError:
                    continue
                row = job_row(summary, suite_dir=child, dataset_root=root)
                items.append(row)
                jid = str(row.get("job_id") or "")
                if jid:
                    claimed.add(jid)
                claimed.update(run_ids_from_summary(summary))
                continue
            progress = load_progress(child)
            if progress is not None:
                row = in_progress_suite_row(progress, suite_dir=child)
                items.append(row)
                jid = str(row.get("job_id") or "")
                if jid:
                    claimed.add(jid)

    claimed.update(suite_run_ids(items))
    for run_id, evidence in iter_attempt_dirs(root, manifest=man):
        if run_id in claimed:
            continue
        if not (evidence / "result.json").is_file():
            # Live/incomplete Attempt — not a finished Job; delete would
            # rmtree a suite that is still writing.
            continue
        items.append(single_job_row(evidence, run_id=run_id))
    items.sort(key=lambda r: str(r.get("started") or r.get("job_id") or ""), reverse=True)

    dataset_id = man.dataset_id if man is not None else None
    version = man.version if man is not None else None
    if dataset_id is None:
        from ageval.harbor.layout import open_harbor_root

        with contextlib.suppress(ConfigError):
            opened = open_harbor_root(root)
            dataset_id = opened.manifest.dataset_id
            version = opened.manifest.version

    return {
        "ok": True,
        "dataset_id": dataset_id,
        "version": version,
        "root": str(root),
        "items": items,
        "count": len(items),
        "commands": commands_for(root),
    }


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
