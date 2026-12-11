"""Dataset open helpers and copyable CLI strings for the local viewer.

One dataset root is `open_dataset`. A directory of datasets is `ageval.viewer.session`.
Package file preview lives in `ageval.viewer.catalog`. Job evidence stays under the
selected dataset root.
"""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict

from ageval.application.local_jobs.display import commands_for as commands_for
from ageval.config.dataset import list_tasks, load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.harbor.layout import open_harbor_root
from ageval.registry.resolve import resolve_dataset_root


class DatasetOverview(TypedDict):
    dataset_id: str
    version: str
    description: str | None
    tasks_root: str
    task_ids: list[str]
    task_count: int
    root: str


def open_dataset(dataset_ref: str | Path) -> Path:
    """Resolve and validate a Dataset root for viewing."""
    return resolve_dataset_root(dataset_ref)


def dataset_overview(root: Path) -> DatasetOverview:
    try:
        man = load_dataset_manifest(root)
    except ConfigError:
        opened = open_harbor_root(root)
        man = opened.manifest
        task_ids = list(opened.task_ids)
    else:
        task_ids = list_tasks(root, manifest=man)
    return {
        "dataset_id": man.dataset_id,
        "version": man.version,
        "description": man.description,
        "tasks_root": man.tasks_root,
        "task_ids": task_ids,
        "task_count": len(task_ids),
        "root": str(root),
    }
