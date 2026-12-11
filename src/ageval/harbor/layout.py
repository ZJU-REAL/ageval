"""Explicit Harbor task and task-set intake (``--layout harbor``).

The flag is required. Nothing here sniffs a tree and decides it is Harbor.
A Harbor tree never needs ``ageval.yaml``, ``task.yaml``, ``run.py``, or
``evaluator.py``. Lock synthesizes an ``ageval.task/1`` document and points
the run and evaluate entrypoints at ``ageval.harbor``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ageval.config.dataset import (
    DATASET_FORMAT,
    DatasetManifest,
    ResolvedTask,
    validate_dataset_id,
)
from ageval.config.digest import file_sha256
from ageval.config.env_refs import expand_embedded_env
from ageval.config.errors import (
    ERROR_HARBOR_LAYOUT_MIX,
    ERROR_HARBOR_REGISTRY,
    ERROR_INVALID_OVERRIDE,
    ERROR_INVALID_PACKAGE,
    ERROR_INVALID_SCHEMA,
    ERROR_MISSING_REFERENCE,
    ERROR_UNKNOWN_PACKAGE_PATH,
    ERROR_UNKNOWN_TASK,
    ConfigError,
)

LAYOUT_AGEVAL = "ageval"
LAYOUT_HARBOR = "harbor"
LAYOUTS = frozenset({LAYOUT_AGEVAL, LAYOUT_HARBOR})

# Stable identity when the tree has no ageval.yaml. The directory name is the id.
HARBOR_DATASET_VERSION = "1"
HARBOR_ROLE = "solver"

RUN_ENTRYPOINT = "ageval.harbor.run:run"
EVAL_ENTRYPOINT = "ageval.harbor.evaluate:evaluate"
REWARD_JSON = "/logs/verifier/reward.json"
REWARD_TEXT = "/logs/verifier/reward.txt"
TEST_SCRIPT = "/tests/test.sh"
SCORING_ENV = "verifier"

ALLOWED_FILES = frozenset(
    {"task.toml", "instruction.md", "README.md", ".gitignore", "profiles.yaml"}
)
ALLOWED_DIRS = frozenset({"environment", "tests", "solution"})

HarborKind = Literal["task", "task-set"]


def require_layout(value: str) -> str:
    """``ageval`` (default) or ``harbor``. Anything else is ``invalid_override``."""
    if not isinstance(value, str):
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            "--layout must be ageval or harbor",
            location="--layout",
        )
    text = value.strip()
    if text not in LAYOUTS:
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            f"unknown --layout {value!r}; expected ageval or harbor",
            location="--layout",
        )
    return text


def is_harbor_tree(root: Path) -> bool:
    """True when a git checkout is a Harbor task, task-set, or rejected index.

    ``registry.json`` counts so the fetch succeeds and lock can raise
    ``harbor_registry_rejected`` instead of "ageval.yaml not found".
    """
    if not root.is_dir():
        return False
    if (root / "registry.json").is_file() or (root / "task.toml").is_file():
        return True
    for child in root.iterdir():
        if child.is_dir() and not child.name.startswith(".") and (child / "task.toml").is_file():
            return True
    return False


@dataclass(frozen=True, slots=True)
class HarborRoot:
    """One CLI path: a single task directory or an implicit task-set."""

    root: Path
    kind: HarborKind
    manifest: DatasetManifest
    task_ids: tuple[str, ...]


def open_harbor_root(dataset_root: Path) -> HarborRoot:
    """Classify *dataset_root*. Does not parse every ``task.toml`` field."""
    root = dataset_root.expanduser().resolve(strict=False)
    if not root.is_dir():
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"dataset root is not a directory: {dataset_root}",
            location=str(dataset_root),
        )
    if (root / "registry.json").is_file():
        raise ConfigError(
            ERROR_HARBOR_REGISTRY,
            "Harbor registry.json indexes are not accepted; pass the task or task-set directory",
            location="registry.json",
        )
    reject_converted_member(root)
    if (root / "task.toml").is_file():
        require_task_files(root)
        return HarborRoot(
            root=root,
            kind="task",
            manifest=_manifest(root),
            task_ids=(root.name,),
        )
    ids = _task_set_ids(root)
    return HarborRoot(
        root=root,
        kind="task-set",
        manifest=_manifest(root),
        task_ids=tuple(ids),
    )


def resolve_harbor_member(opened: HarborRoot, task_id: str | None) -> ResolvedTask:
    """One member.

    A single-task directory has one id, its directory name. The CLI rejects
    ``--task`` there. The suite still locks that id, so the matching name is
    accepted and any other name is not.
    """
    if opened.kind == "task":
        tid = opened.root.name
        supplied = str(task_id or "").strip()
        if supplied and supplied != tid:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                "--task is not valid for a single Harbor task directory",
                location="--task",
            )
        task_dir = opened.root
    else:
        if not task_id or not str(task_id).strip():
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                "--task is required to lock one member of a Harbor task-set",
                location="--task",
            )
        tid = str(task_id).strip()
        if tid not in opened.task_ids:
            raise ConfigError(
                ERROR_UNKNOWN_TASK,
                f"unknown task_id: {tid!r} (not a member of this Harbor task-set)",
                location=tid,
            )
        task_dir = opened.root / tid
    return ResolvedTask(
        dataset_root=opened.root,
        task_id=tid,
        task_dir=task_dir,
        task_config_path=task_dir / "task.toml",
        dataset_id=opened.manifest.dataset_id,
        dataset_version=opened.manifest.version,
    )


def resolve_harbor_probe_task(root: Path, task_ids: list[str]) -> str:
    """Pick the single task ``--probe`` locks for a resolved Harbor root."""
    opened = open_harbor_root(root)
    if opened.kind == "task":
        if task_ids:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                "--task is not valid for a single Harbor task directory",
                location="--task",
            )
        return opened.task_ids[0]
    if len(task_ids) != 1:
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            "probe requires one --task for a Harbor task-set",
            location="--task",
        )
    if task_ids[0] not in opened.task_ids:
        raise ConfigError(
            ERROR_UNKNOWN_TASK,
            f"unknown task_id: {task_ids[0]!r} (not a member of this Harbor task-set)",
            location="--task",
        )
    return task_ids[0]


def filter_harbor_tasks(opened: HarborRoot, selected: list[str]) -> list[str]:
    """Suite filter. A single task rejects any ``--task``; a task-set may filter."""
    if opened.kind == "task":
        if selected:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                "--task is not valid for a single Harbor task directory",
                location="--task",
            )
        return list(opened.task_ids)
    if not selected:
        return list(opened.task_ids)
    unknown = [item for item in selected if item not in opened.task_ids]
    if unknown:
        raise ConfigError(
            ERROR_UNKNOWN_TASK,
            f"unknown task_id: {unknown[0]!r} (not a member of this Harbor task-set)",
            location=unknown[0],
        )
    return list(selected)


def compute_harbor_eval_digest(root: Path, opened: HarborRoot) -> str:
    """Scoring digest for a Harbor tree that has no ``ageval.yaml``.

    Covers ``task.toml``, ``instruction.md``, and the ``tests``, ``environment``,
    and ``solution`` directories. Profiles and README files stay out.
    """
    bases = (
        [opened.root] if opened.kind == "task" else [opened.root / tid for tid in opened.task_ids]
    )
    rels: set[str] = set()
    for base in bases:
        for name in ("task.toml", "instruction.md"):
            path = base / name
            if path.is_file():
                rels.add(path.relative_to(root).as_posix())
        for dirname in ("tests", "environment", "solution"):
            folder = base / dirname
            if not folder.is_dir():
                continue
            for file_path in sorted(folder.rglob("*")):
                if not file_path.is_file():
                    continue
                if "__pycache__" in file_path.parts or file_path.name.endswith(".pyc"):
                    continue
                rels.add(file_path.relative_to(root).as_posix())
    lines = [f"{file_sha256(root / rel)}  {rel}\n" for rel in sorted(rels)]
    blob = "".join(lines).encode("utf-8")
    return f"sha256:{hashlib.sha256(blob).hexdigest()}"


def expand_harbor_env(env: dict[str, str]) -> dict[str, str]:
    """Resolve ``${VAR}`` templates in memory. The lock keeps the authored text."""
    return {
        key: expand_embedded_env(value, location=f"environment.env.{key}")
        for key, value in env.items()
    }


# --- classification ----------------------------------------------------------


def _manifest(root: Path) -> DatasetManifest:
    return DatasetManifest(
        format=DATASET_FORMAT,
        dataset_id=_dataset_id(root.name),
        version=HARBOR_DATASET_VERSION,
        tasks_root=".",
        description=None,
    )


def _dataset_id(name: str) -> str:
    text = name.strip().lower().replace("_", "-")
    text = re.sub(r"[^a-z0-9./-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-./")
    if not text:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"directory name {name!r} cannot be used as a dataset_id",
            location="/dataset_id",
        )
    validate_dataset_id(text)
    return text


def reject_converted_member(root: Path) -> None:
    """An ageval port (``task.yaml`` + ``data/`` + ``evaluation/``, or ``ageval.yaml``)."""
    converted = (
        (root / "task.yaml").is_file()
        and (root / "data").is_dir()
        and (root / "evaluation").is_dir()
    )
    if converted or (root / "ageval.yaml").is_file():
        raise ConfigError(
            ERROR_HARBOR_LAYOUT_MIX,
            "path looks like an ageval package; --layout harbor does not convert it",
            location=str(root.name),
        )


def require_task_files(task_dir: Path) -> None:
    if not (task_dir / "instruction.md").is_file():
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            "instruction.md not found",
            location="instruction.md",
        )
    if not (task_dir / "tests" / "test.sh").is_file():
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            "tests/test.sh not found",
            location="tests/test.sh",
        )


def _task_set_ids(root: Path) -> list[str]:
    ids: list[str] = []
    for child in sorted(root.iterdir(), key=lambda path: path.name):
        if child.name.startswith(".") or child.name == "__pycache__":
            continue
        if not child.is_dir():
            continue
        if (child / "task.toml").is_file():
            reject_converted_member(child)
            ids.append(child.name)
            continue
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"task-set child {child.name!r} is not a Harbor task (missing task.toml)",
            location=child.name,
        )
    if not ids:
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            "not a Harbor task or task-set (no task.toml)",
            location=str(root),
        )
    return ids


def reject_unknown_top_level(root: Path) -> None:
    for child in root.iterdir():
        name = child.name
        if name.startswith(".") or name == "__pycache__":
            continue
        if child.is_dir():
            if name not in ALLOWED_DIRS:
                raise ConfigError(
                    ERROR_UNKNOWN_PACKAGE_PATH,
                    f"unknown top-level directory: {name}",
                    location=name,
                )
        elif name not in ALLOWED_FILES:
            raise ConfigError(
                ERROR_UNKNOWN_PACKAGE_PATH,
                f"unknown top-level file: {name}",
                location=name,
            )
