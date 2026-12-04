"""Attempt record layout owned by evidence — result.json and run-dir inference.

Writers and readers must use these helpers so layout strings are not copied.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, TypedDict

from ageval.evidence.trajectory import TRAJECTORY_FILENAME

RESULT_FILENAME = "result.json"

_SEALED_RESULT_RE = re.compile(r"^result\.sealed-(\d+)\.json$")
_SEALED_TRAJECTORY_RE = re.compile(r"^trajectory\.sealed-(\d+)\.jsonl$")


class SealedArchive(TypedDict):
    """Filenames a settled verdict was moved to before a resume continues."""

    index: int
    archived_result: str
    archived_trajectory: str | None


def infer_dataset_root_from_run_dir(run_dir: Path | str) -> Path | None:
    """Infer Dataset root when *run_dir* is ``…/.ageval/runs/<run_id>``."""
    p = Path(run_dir).resolve(strict=False)
    if p.parent.name == "runs" and p.parent.parent.name == ".ageval":
        return p.parent.parent.parent
    return None


def result_path(run_dir: Path | str) -> Path:
    return Path(run_dir) / RESULT_FILENAME


def write_attempt_result(run_dir: Path | str, doc: dict[str, Any]) -> Path:
    """Atomically write sealed ``result.json`` under the Attempt run directory."""
    path = result_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    raw = json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False, default=str) + "\n"
    tmp.write_text(raw, encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_attempt_result(run_dir: Path | str) -> dict[str, Any] | None:
    """Read ``result.json`` when present and parseable as an object."""
    path = result_path(run_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def has_attempt_result(run_dir: Path | str) -> bool:
    return result_path(run_dir).is_file()


def _next_sealed_index(root: Path) -> int:
    highest = 0
    for path in root.iterdir():
        match = _SEALED_RESULT_RE.match(path.name) or _SEALED_TRAJECTORY_RE.match(path.name)
        if match is not None:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def archive_sealed_verdict(run_dir: Path | str) -> SealedArchive:
    """Move a settled ``result.json`` / ``trajectory.jsonl`` aside before a resume.

    The Attempt keeps its id. The prior verdict is preserved under the next
    free ``sealed-<n>`` index and never overwritten, so a later re-seal writes
    a fresh ``result.json`` while the earlier settlement stays readable.
    """
    root = Path(run_dir)
    index = _next_sealed_index(root)
    archived_result = f"result.sealed-{index}.json"
    os.replace(result_path(root), root / archived_result)
    trajectory = root / TRAJECTORY_FILENAME
    archived_trajectory: str | None = None
    if trajectory.is_file():
        archived_trajectory = f"trajectory.sealed-{index}.jsonl"
        os.replace(trajectory, root / archived_trajectory)
    return {
        "index": index,
        "archived_result": archived_result,
        "archived_trajectory": archived_trajectory,
    }
