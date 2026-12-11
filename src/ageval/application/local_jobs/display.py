"""CLI command hints and task-table filtering, sorting, and pagination."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import cmp_to_key
from pathlib import Path
from typing import Any, TypedDict

from ageval.config.errors import ConfigError

_TASK_SORT_KEYS = frozenset({"task_id", "agent_label", "model_label", "score", "status"})
_NATURAL_CHUNK = re.compile(r"(\d+)")
DEFAULT_TASK_PAGE_SIZE = 50
MAX_TASK_PAGE_SIZE = 200


class PaceRow(TypedDict):
    task_id: object
    status: object
    score: object
    duration_ms: object
    finished_at: object
    run_id: object
    attempt_run_ids: list[object]


def _harbor_kind(root: Path) -> str | None:
    """``task`` or ``task-set`` when view can open this directory as Harbor."""
    from ageval.harbor.layout import open_harbor_root

    try:
        return open_harbor_root(root).kind
    except ConfigError:
        return None


def commands_for(root: Path, *, task_id: str | None = None) -> dict[str, str]:
    """Copyable CLI strings matching the current public surface."""
    try:
        display = str(root.relative_to(Path.cwd()))
    except ValueError:
        display = str(root)

    harbor_kind = _harbor_kind(root)
    layout = " --layout harbor" if harbor_kind else ""
    if harbor_kind == "task":
        # A single Harbor directory rejects --task. The suite still locks by name.
        return {
            "tasks": f"ageval tasks {display}{layout}",
            "run_suite": f"ageval run {display}{layout}",
            "lock_suite_hint": f"ageval lock {display}{layout}",
        }

    cmds: dict[str, str] = {
        "tasks": f"ageval tasks {display}{layout}",
        "run_suite": f"ageval run {display}{layout}",
        "lock_suite_hint": f"ageval lock {display}{layout} --task <task_id>",
    }
    if task_id:
        cmds["run_task"] = f"ageval run {display}{layout} --task {task_id}"
        cmds["lock_task"] = f"ageval lock {display}{layout} --task {task_id}"
    return cmds


def _error_present(error: object) -> bool:
    if error is None or error == "":
        return False
    return isinstance(error, (str, dict))


def _error_fields(error: object) -> tuple[str, str] | None:
    if not isinstance(error, dict):
        return None
    title = error.get("title")
    message = error.get("message")
    title_s = title.strip() if isinstance(title, str) else ""
    message_s = message.strip() if isinstance(message, str) else ""
    if not title_s and not message_s:
        return None
    if message_s == title_s:
        message_s = ""
    return title_s, message_s


def _plain_error(error: object) -> str:
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        return json.dumps(error, ensure_ascii=False, separators=(",", ":"))
    if error is None or error == "":
        return ""
    return str(error)


def _reason_text(row: Mapping[str, object]) -> str:
    """Same key the task-table reason filter uses in the Viewer."""
    status = str(row.get("status") or "").upper()
    error = row.get("error")
    if status == "ERROR" or _error_present(error):
        fields = _error_fields(error)
        if fields is not None:
            title, message = fields
            if title:
                return title
            if message:
                return message
        return _plain_error(error)
    limit = row.get("limit")
    if isinstance(limit, str) and limit.strip():
        return limit.strip()
    return ""


def _distinct_reasons(rows: list[Mapping[str, object]]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for row in rows:
        value = _reason_text(row)
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _natural_cmp(left: str, right: str) -> int:
    left_parts = _NATURAL_CHUNK.split(left.casefold())
    right_parts = _NATURAL_CHUNK.split(right.casefold())
    for lpart, rpart in zip(left_parts, right_parts, strict=False):
        if lpart == rpart:
            continue
        if lpart.isdigit() and rpart.isdigit():
            diff = int(lpart) - int(rpart)
            return -1 if diff < 0 else 1 if diff > 0 else 0
        if lpart < rpart:
            return -1
        return 1
    return (len(left_parts) > len(right_parts)) - (len(left_parts) < len(right_parts))


def _cmp_task_values(left: object, right: object, direction: str) -> int:
    """Nulls stay last. Numbers compare as numbers. Text is numeric-aware."""
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1
    mul = 1 if direction == "asc" else -1
    if (
        isinstance(left, (int, float))
        and isinstance(right, (int, float))
        and not isinstance(left, bool)
        and not isinstance(right, bool)
    ):
        diff = float(left) - float(right)
        if diff < 0:
            return -mul
        if diff > 0:
            return mul
        return 0
    return mul * _natural_cmp(str(left), str(right))


def _pace_row(row: Mapping[str, object]) -> PaceRow:
    run_ids = row.get("attempt_run_ids")
    return {
        "task_id": row.get("task_id"),
        "status": row.get("status"),
        "score": row.get("score"),
        "duration_ms": row.get("duration_ms"),
        "finished_at": row.get("finished_at"),
        "run_id": row.get("run_id"),
        "attempt_run_ids": list(run_ids) if isinstance(run_ids, list) else [],
    }


def paginate_job_tasks(
    payload: Mapping[str, Any],
    *,
    page: int,
    page_size: int,
    reason: str,
    sort: str | None,
    direction: str | None,
) -> dict[str, Any]:
    """One page of task rows, plus a slim pace row for every task.

    The duration plot reads ``pace`` (the whole suite). The table reads
    ``tasks`` (this page only). Omitting ``page`` keeps the unpaged payload.
    """
    raw_tasks = payload.get("tasks")
    tasks: list[Mapping[str, object]] = (
        [row for row in raw_tasks if isinstance(row, dict)] if isinstance(raw_tasks, list) else []
    )
    pace = [_pace_row(row) for row in tasks]
    reasons = _distinct_reasons(tasks)
    filtered = tasks
    reason_key = reason.strip()
    if reason_key and reason_key != "all":
        filtered = [row for row in tasks if _reason_text(row) == reason_key]
    ordered = list(filtered)
    sort_key = sort if sort in _TASK_SORT_KEYS else None
    sort_dir = direction if direction in {"asc", "desc"} else None
    if sort_key and sort_dir:
        ordered.sort(
            key=cmp_to_key(
                lambda left, right: _cmp_task_values(
                    left.get(sort_key), right.get(sort_key), sort_dir
                )
            )
        )
    size = page_size if isinstance(page_size, int) else DEFAULT_TASK_PAGE_SIZE
    size = min(MAX_TASK_PAGE_SIZE, max(1, size))
    pages = max(1, (len(ordered) + size - 1) // size) if ordered else 1
    current = min(max(int(page), 1), pages)
    start = (current - 1) * size
    out: dict[str, Any] = dict(payload)
    out["tasks"] = ordered[start : start + size]
    out["task_count"] = len(tasks)
    out["total"] = len(ordered)
    out["page"] = current
    out["page_size"] = size
    out["pace"] = pace
    out["reasons"] = reasons
    return out
