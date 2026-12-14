"""Derived, rebuildable SQLite index (WAL) alongside ``.ageval/runs/``.

``.ageval/runs/`` and ``.ageval/suite-runs/`` files remain the canonical source
of truth. This index is a derived cache at ``.ageval/runs/.index.sqlite3`` that
supports incremental upsert on write, mtime/stat-signature reconciliation on
read, and transparent full rebuild if the SQLite file is deleted or corrupt.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ageval.config.dataset import load_dataset_manifest
from ageval.config.errors import ConfigError
from ageval.config.overlay_files import overlay_paths_from_job_overlay
from ageval.config.profiles import (
    display_labels_from_overlay,
    join_display_names,
    reasoning_effort_from_overlay,
    reasoning_effort_from_profile,
)
from ageval.evidence.attempt_record import RESULT_FILENAME
from ageval.evidence.fork_cuts import fork_marker
from ageval.evidence.locators import (
    default_index_path,
    default_runs_root,
    default_suite_runs_root,
    infer_dataset_root,
    safe_id_segment,
)
from ageval.evidence.replay_input import replay_marker
from ageval.evidence.trajectory import TRAJECTORY_FILENAME

INDEX_SCHEMA_VERSION = 3
_SQLITE_IN_CHUNK = 500
DEFAULT_JOB_PAGE_SIZE = 50
MAX_JOB_PAGE_SIZE = 200
DEFAULT_WARM_RECONCILE_TTL_SECONDS = 1.5
_USAGE_BACKFILL_BATCH_SIZE = 100
_JOB_SORT_SQL: dict[str, tuple[str, str]] = {
    "started": (
        "(started IS NULL) ASC, started ASC, job_id ASC",
        "(started IS NULL) ASC, started DESC, job_id DESC",
    ),
    "job_name": ("LOWER(display_name) ASC, job_id ASC", "LOWER(display_name) DESC, job_id DESC"),
    "agent_label": (
        "(agent_label = '') ASC, LOWER(agent_label) ASC, job_id DESC",
        "(agent_label = '') ASC, LOWER(agent_label) DESC, job_id DESC",
    ),
    "model_label": (
        "(model_label = '') ASC, LOWER(model_label) ASC, job_id DESC",
        "(model_label = '') ASC, LOWER(model_label) DESC, job_id DESC",
    ),
    "environment": (
        "(environment IS NULL OR environment = '') ASC, "
        "LOWER(COALESCE(environment, '')) ASC, job_id DESC",
        "(environment IS NULL OR environment = '') ASC, "
        "LOWER(COALESCE(environment, '')) DESC, job_id DESC",
    ),
    "pass_rate": (
        "(pass_rate IS NULL) ASC, pass_rate ASC, job_id DESC",
        "(pass_rate IS NULL) ASC, pass_rate DESC, job_id DESC",
    ),
    "result": (
        "(mean_score IS NULL) ASC, mean_score ASC, job_id DESC",
        "(mean_score IS NULL) ASC, mean_score DESC, job_id DESC",
    ),
    "mean_score": (
        "(mean_score IS NULL) ASC, mean_score ASC, job_id DESC",
        "(mean_score IS NULL) ASC, mean_score DESC, job_id DESC",
    ),
    "trials_total": (
        "(trials_total IS NULL) ASC, trials_total ASC, job_id DESC",
        "(trials_total IS NULL) ASC, trials_total DESC, job_id DESC",
    ),
}

SuiteMetricsProjector = Callable[
    [Mapping[str, object]],
    tuple[Mapping[str, object], Sequence[Mapping[str, object]]],
]

_DROP_STATEMENTS: tuple[str, ...] = (
    "DROP TABLE IF EXISTS index_meta",
    "DROP TABLE IF EXISTS suite_run_claims",
    "DROP TABLE IF EXISTS suites",
    "DROP TABLE IF EXISTS attempts",
)

_DDL_STATEMENTS: tuple[str, ...] = (
    """
CREATE TABLE IF NOT EXISTS attempts (
    run_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL,
    dir_mtime_ns INTEGER NOT NULL,
    files_sig TEXT NOT NULL,
    has_result INTEGER NOT NULL,
    attempt_id TEXT,
    task_id TEXT,
    dataset_id TEXT,
    dataset_version TEXT,
    status TEXT,
    score REAL,
    exit_code INTEGER,
    agent_label TEXT NOT NULL DEFAULT '',
    model_label TEXT NOT NULL DEFAULT '',
    provider_label TEXT NOT NULL DEFAULT '',
    environment TEXT,
    reasoning_effort TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT,
    duration_ms REAL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    cached_tokens INTEGER,
    cost_usd REAL,
    error_json TEXT,
    limit_name TEXT,
    overlays_json TEXT NOT NULL DEFAULT '[]',
    job_overlay_json TEXT,
    fork_json TEXT,
    replay_json TEXT,
    is_replay INTEGER NOT NULL DEFAULT 0,
    usage_backfill_pending INTEGER NOT NULL DEFAULT 0,
    lock_has_identity INTEGER NOT NULL DEFAULT 0,
    indexed_at_ns INTEGER NOT NULL
)
""",
    "CREATE INDEX IF NOT EXISTS idx_attempts_task_id ON attempts(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_status ON attempts(status)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_started_at ON attempts(started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_has_result ON attempts(has_result)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_agent_label ON attempts(agent_label)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_model_label ON attempts(model_label)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_usage_pending "
    "ON attempts(usage_backfill_pending) WHERE usage_backfill_pending = 1",
    """
CREATE TABLE IF NOT EXISTS suites (
    dir_name TEXT PRIMARY KEY,
    suite_run_id TEXT NOT NULL,
    dir_mtime_ns INTEGER NOT NULL,
    files_sig TEXT NOT NULL,
    has_summary INTEGER NOT NULL,
    has_progress INTEGER NOT NULL,
    summary_valid INTEGER NOT NULL DEFAULT 1,
    metrics_projected INTEGER NOT NULL DEFAULT 0,
    dataset_id TEXT,
    dataset_version TEXT,
    status TEXT,
    agent_label TEXT NOT NULL DEFAULT '',
    model_label TEXT NOT NULL DEFAULT '',
    provider_label TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    environment TEXT,
    created_at TEXT,
    duration TEXT,
    n_attempts INTEGER,
    exit_code INTEGER,
    pass_rate REAL,
    mean_score REAL,
    n_tasks INTEGER NOT NULL DEFAULT 0,
    trials_total INTEGER NOT NULL DEFAULT 0,
    n_pass INTEGER NOT NULL DEFAULT 0,
    n_fail INTEGER NOT NULL DEFAULT 0,
    n_error INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    cached_tokens INTEGER,
    cost_usd REAL,
    metrics_json TEXT,
    task_refs_json TEXT NOT NULL DEFAULT '[]',
    claimed_run_ids_json TEXT NOT NULL DEFAULT '[]',
    overlays_json TEXT NOT NULL DEFAULT '[]',
    job_overlay_json TEXT,
    has_overlay_axes INTEGER NOT NULL DEFAULT 0,
    progress_json TEXT,
    note TEXT,
    first_run_id TEXT,
    config_json TEXT NOT NULL DEFAULT '{}',
    indexed_at_ns INTEGER NOT NULL
)
""",
    "CREATE INDEX IF NOT EXISTS idx_suites_suite_run_id ON suites(suite_run_id)",
    "CREATE INDEX IF NOT EXISTS idx_suites_dataset_id ON suites(dataset_id)",
    "CREATE INDEX IF NOT EXISTS idx_suites_created_at ON suites(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_suites_status ON suites(status)",
    "CREATE INDEX IF NOT EXISTS idx_suites_agent_label ON suites(agent_label)",
    "CREATE INDEX IF NOT EXISTS idx_suites_model_label ON suites(model_label)",
    """
CREATE TABLE IF NOT EXISTS suite_run_claims (
    suite_dir_name TEXT NOT NULL,
    run_id TEXT NOT NULL,
    is_previous INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (suite_dir_name, run_id, is_previous)
)
""",
    "CREATE INDEX IF NOT EXISTS idx_suite_run_claims_run_id ON suite_run_claims(run_id)",
    """
CREATE TABLE IF NOT EXISTS index_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
""",
)

_ATTEMPT_COLUMNS = (
    "run_id, rel_path, dir_mtime_ns, files_sig, has_result, attempt_id, task_id, "
    "dataset_id, dataset_version, status, score, exit_code, agent_label, model_label, "
    "provider_label, environment, reasoning_effort, started_at, finished_at, duration_ms, "
    "prompt_tokens, completion_tokens, cached_tokens, cost_usd, error_json, limit_name, "
    "overlays_json, job_overlay_json, fork_json, replay_json, is_replay, "
    "usage_backfill_pending, lock_has_identity, indexed_at_ns"
)

_SUITE_COLUMNS_NO_REFS = (
    "dir_name, suite_run_id, dir_mtime_ns, files_sig, has_summary, has_progress, "
    "summary_valid, metrics_projected, dataset_id, dataset_version, status, agent_label, "
    "model_label, provider_label, reasoning_effort, environment, created_at, duration, "
    "n_attempts, exit_code, pass_rate, mean_score, n_tasks, trials_total, n_pass, n_fail, "
    "n_error, prompt_tokens, completion_tokens, cached_tokens, cost_usd, metrics_json, "
    "'[]', claimed_run_ids_json, overlays_json, job_overlay_json, has_overlay_axes, "
    "progress_json, note, first_run_id, config_json, indexed_at_ns"
)

_SUITE_COLUMNS = (
    "dir_name, suite_run_id, dir_mtime_ns, files_sig, has_summary, has_progress, "
    "summary_valid, metrics_projected, dataset_id, dataset_version, status, agent_label, "
    "model_label, provider_label, reasoning_effort, environment, created_at, duration, "
    "n_attempts, exit_code, pass_rate, mean_score, n_tasks, trials_total, n_pass, n_fail, "
    "n_error, prompt_tokens, completion_tokens, cached_tokens, cost_usd, metrics_json, "
    "task_refs_json, claimed_run_ids_json, overlays_json, job_overlay_json, has_overlay_axes, "
    "progress_json, note, first_run_id, config_json, indexed_at_ns"
)


@dataclass(frozen=True)
class IndexedAttempt:
    """Derived summary row for one Attempt directory under ``.ageval/runs/``."""

    run_id: str
    rel_path: str
    dir_mtime_ns: int
    files_sig: str
    has_result: bool
    attempt_id: str | None
    task_id: str | None
    dataset_id: str | None
    dataset_version: str | None
    status: str | None
    score: float | None
    exit_code: int | None
    agent_label: str
    model_label: str
    provider_label: str
    environment: str | None
    reasoning_effort: str
    started_at: str | None
    finished_at: str | None
    duration_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cached_tokens: int | None
    cost_usd: float | None
    error: object
    limit_name: str | None
    overlays: tuple[str, ...]
    job_overlay: dict[str, object] | None
    fork: dict[str, object] | None
    replay: dict[str, object] | None
    lock_has_identity: bool


@dataclass(frozen=True)
class IndexedSuite:
    """Derived summary row for one Suite directory under ``.ageval/suite-runs/``."""

    dir_name: str
    suite_run_id: str
    dir_mtime_ns: int
    files_sig: str
    has_summary: bool
    has_progress: bool
    summary_valid: bool
    metrics_projected: bool
    dataset_id: str | None
    dataset_version: str | None
    status: str | None
    agent_label: str
    model_label: str
    provider_label: str
    reasoning_effort: str
    environment: str | None
    created_at: str | None
    duration: str | None
    n_attempts: int | None
    exit_code: int | None
    pass_rate: float | None
    mean_score: float | None
    n_tasks: int
    n_pass: int
    n_fail: int
    n_error: int
    prompt_tokens: int | None
    completion_tokens: int | None
    cached_tokens: int | None
    cost_usd: float | None
    metrics: dict[str, object] | None
    task_refs: list[dict[str, object]]
    claimed_run_ids: tuple[str, ...]
    overlays: tuple[str, ...]
    job_overlay: dict[str, object] | None
    progress: dict[str, object] | None
    note: str | None
    first_run_id: str | None
    actors_summary: list[dict[str, object]]
    config_fingerprint: str | None
    config_homogeneous: bool | None
    plugins: list[dict[str, object]]


@dataclass(frozen=True)
class JobFacets:
    """Distinct filter values across all indexed jobs in one dataset."""

    kind: tuple[str, ...]
    source: tuple[str, ...]
    agent: tuple[str, ...]
    model: tuple[str, ...]

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "kind": list(self.kind),
            "source": list(self.source),
            "agent": list(self.agent),
            "model": list(self.model),
        }


@dataclass(frozen=True)
class JobsQueryPage:
    """One SQLite-filtered, sorted, optionally paginated slice of local jobs."""

    rows: list[IndexedSuite | IndexedAttempt]
    total: int
    page: int | None
    page_size: int | None
    finished_suites: int
    facets: JobFacets


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_UNIFIED_JOBS_CTE = """
WITH unified_jobs AS (
    SELECT
        'suite' AS row_kind,
        s.dir_name AS row_key,
        COALESCE(NULLIF(s.suite_run_id, ''), s.dir_name) AS job_id,
        COALESCE(NULLIF(s.suite_run_id, ''), s.dir_name) AS display_name,
        '' AS task_id,
        COALESCE(s.dataset_id, '') AS dataset_id,
        COALESCE(s.dataset_version, '') AS dataset_version,
        CASE
            WHEN s.has_summary = 0 THEN ''
            WHEN s.has_overlay_axes = 0 AND fa.run_id IS NOT NULL AND fa.agent_label != ''
                THEN fa.agent_label
            ELSE s.agent_label
        END AS agent_label,
        CASE
            WHEN s.has_summary = 0 THEN ''
            WHEN s.has_overlay_axes = 0 AND fa.run_id IS NOT NULL AND fa.model_label != ''
                THEN fa.model_label
            ELSE s.model_label
        END AS model_label,
        CASE
            WHEN s.has_summary = 0 THEN NULL
            WHEN s.has_overlay_axes = 0 AND fa.run_id IS NOT NULL
                THEN COALESCE(s.environment, fa.environment)
            ELSE s.environment
        END AS environment,
        s.pass_rate AS pass_rate,
        s.mean_score AS mean_score,
        s.created_at AS started,
        s.trials_total AS trials_total,
        LOWER(COALESCE(s.status, '')) AS status_lower
    FROM suites s
    LEFT JOIN attempts fa ON fa.run_id = s.first_run_id
    WHERE s.summary_valid = 1

    UNION ALL

    SELECT
        'single' AS row_kind,
        a.run_id AS row_key,
        a.run_id AS job_id,
        COALESCE(NULLIF(a.task_id, ''), 'single') AS display_name,
        COALESCE(a.task_id, '') AS task_id,
        COALESCE(a.dataset_id, '') AS dataset_id,
        COALESCE(a.dataset_version, '') AS dataset_version,
        a.agent_label AS agent_label,
        a.model_label AS model_label,
        a.environment AS environment,
        CASE
            WHEN a.is_replay = 1 THEN NULL
            WHEN UPPER(COALESCE(a.status, '')) = 'PASS' THEN 1.0
            ELSE 0.0
        END AS pass_rate,
        CASE
            WHEN a.is_replay = 1 THEN NULL
            ELSE a.score
        END AS mean_score,
        a.started_at AS started,
        1 AS trials_total,
        LOWER(COALESCE(a.status, '')) AS status_lower
    FROM attempts a
    WHERE a.has_result = 1
      AND NOT EXISTS (
          SELECT 1 FROM suite_run_claims c
          JOIN suites s ON s.dir_name = c.suite_dir_name
          WHERE c.run_id = a.run_id AND c.is_previous = 0 AND s.summary_valid = 1
      )
      AND NOT EXISTS (
          SELECT 1 FROM suites s
          WHERE s.summary_valid = 1
            AND (s.suite_run_id = a.run_id OR s.dir_name = a.run_id)
      )
)
"""


@dataclass(frozen=True)
class SyncOutcome:
    """Result of an ``EvidenceIndex.sync`` call."""

    indexing: bool = False
    ran_sync: bool = False
    background_started: bool = False


@dataclass
class _BgSyncState:
    """Per-dataset in-process background sync & warm TTL coordinator."""

    running: bool = False
    resync_requested: bool = False
    backfill_requested: bool = False
    done_event: threading.Event = field(default_factory=threading.Event)
    last_sync_mono: float | None = None
    last_runs_mtime: str | None = None
    last_other_sig: str | None = None
    last_db_inode: tuple[int, int] | None = None
    active_sqlite_ops: int = 0
    sqlite_op_matched_before: bool = False

    def __post_init__(self) -> None:
        self.done_event.set()


_BG_LOCK = threading.Lock()
_BG_STATES: dict[Path, _BgSyncState] = {}


def _bg_state_for(db_path: Path) -> _BgSyncState:
    key = db_path.resolve(strict=False)
    with _BG_LOCK:
        state = _BG_STATES.get(key)
        if state is None:
            state = _BgSyncState()
            _BG_STATES[key] = state
        return state


def _db_file_identity(db_path: Path) -> tuple[int, int] | None:
    try:
        st = db_path.stat()
    except OSError:
        return None
    if st.st_size < 100:
        return None
    return (st.st_dev, st.st_ino)


def _dir_mtime_token(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "-"
    return str(st.st_mtime_ns)


def _parent_dirs_sig(dataset_root: Path, *, tasks_root_name: str = "tasks") -> tuple[str, str]:
    """Return ``(runs_mtime, other_parent_dirs_sig)`` via O(1) parent-directory stats."""
    runs_mtime = _dir_mtime_token(default_runs_root(dataset_root))
    other_sig = "|".join(
        (
            _dir_mtime_token(default_suite_runs_root(dataset_root)),
            _dir_mtime_token(dataset_root / tasks_root_name),
        )
    )
    return runs_mtime, other_sig


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == int(value):
        return int(value)
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _as_str(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def _read_json_dict(path: Path) -> tuple[bool, dict[str, object] | None]:
    """Return ``(exists, parsed_dict_or_none)``."""
    if not path.is_file():
        return False, None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return True, None
    return True, loaded if isinstance(loaded, dict) else None


def _json_dumps_or_none(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _json_loads_dict(raw: str | None) -> dict[str, object] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _json_loads_list(raw: str | None) -> list[object]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _json_loads_any(raw: str | None) -> object:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _file_stat_token(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "-"
    return f"{st.st_mtime_ns}:{st.st_size}"


def _attempt_files_sig(run_dir: Path, dir_mtime_ns: int) -> str:
    tokens = [
        str(dir_mtime_ns),
        _file_stat_token(run_dir / RESULT_FILENAME),
        _file_stat_token(run_dir / "lock.json"),
        _file_stat_token(run_dir / "summary.json"),
        _file_stat_token(run_dir / TRAJECTORY_FILENAME),
    ]
    return "|".join(tokens)


def _suite_files_sig(suite_dir: Path, dir_mtime_ns: int) -> str:
    tokens = [
        str(dir_mtime_ns),
        _file_stat_token(suite_dir / "summary.json"),
        _file_stat_token(suite_dir / "progress.json"),
    ]
    return "|".join(tokens)


def _usage_numbers_from_mapping(
    usage: Mapping[str, object] | None,
) -> tuple[int | None, int | None, int | None, float | None]:
    if not isinstance(usage, Mapping):
        return None, None, None, None
    unavailable = usage.get("unavailable")
    if isinstance(unavailable, str) and unavailable.strip():
        return None, None, None, None
    prompt = _as_int(usage.get("prompt_tokens"))
    if prompt is None:
        prompt = _as_int(usage.get("input_tokens"))
    completion = _as_int(usage.get("completion_tokens"))
    if completion is None:
        completion = _as_int(usage.get("output_tokens"))
    cached = _as_int(usage.get("cached_tokens"))
    if cached is None:
        cached = _as_int(usage.get("cached_read_tokens"))
    cost = _as_float(usage.get("cost_usd"))
    if cost is None:
        cost = _as_float(usage.get("cost_usd_estimated"))
    return prompt, completion, cached, cost


def _usage_from_trajectory(
    traj_path: Path,
) -> tuple[int | None, int | None, int | None, float | None]:
    if not traj_path.is_file():
        return None, None, None, None
    prompt_total = 0
    completion_total = 0
    cached_total = 0
    cost_total = 0.0
    saw_prompt = False
    saw_completion = False
    saw_cached = False
    saw_cost = False
    try:
        with traj_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                raw = line.strip()
                if not raw or '"terminal"' not in raw:
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict) or obj.get("type") != "terminal":
                    continue
                usage = obj.get("usage")
                if not isinstance(usage, Mapping):
                    continue
                p, c, k, usd = _usage_numbers_from_mapping(usage)
                if p is not None:
                    prompt_total += p
                    saw_prompt = True
                if c is not None:
                    completion_total += c
                    saw_completion = True
                if k is not None:
                    cached_total += k
                    saw_cached = True
                if usd is not None:
                    cost_total += usd
                    saw_cost = True
    except OSError:
        return None, None, None, None
    return (
        prompt_total if saw_prompt else None,
        completion_total if saw_completion else None,
        cached_total if saw_cached else None,
        cost_total if saw_cost else None,
    )


def _extract_attempt_timing(
    summary: Mapping[str, object] | None,
    result: Mapping[str, object] | None,
) -> tuple[str | None, str | None, float | None]:
    for doc in (summary, result):
        if not isinstance(doc, Mapping):
            continue
        timing = doc.get("phase_timing")
        if not isinstance(timing, Mapping):
            nested = doc.get("result")
            timing = nested.get("phase_timing") if isinstance(nested, Mapping) else None
        if isinstance(timing, Mapping):
            started = _as_str(timing.get("started_at"))
            finished = _as_str(timing.get("finished_at"))
            duration_ms = _as_float(timing.get("total_ms"))
            if started is not None or finished is not None or duration_ms is not None:
                return started, finished, duration_ms
        started_top = _as_str(doc.get("started_at")) or _as_str(doc.get("started"))
        if started_top is not None:
            return started_top, None, None
    return None, None, None


def _environment_from_overlay(overlay: Mapping[str, object] | None) -> str | None:
    if not isinstance(overlay, Mapping):
        return None
    return _as_str(overlay.get("environment"))


def _attempt_environment(
    lock: Mapping[str, object],
    result: Mapping[str, object],
) -> str | None:
    for raw in (lock.get("environment"), result.get("kind")):
        text = _as_str(raw)
        if text is not None:
            return text
    overlay = lock.get("job_overlay")
    return _environment_from_overlay(overlay if isinstance(overlay, Mapping) else None)


def _attempt_labels(
    lock: Mapping[str, object],
    result: Mapping[str, object],
) -> tuple[str, str]:
    agent = _as_str(result.get("agent_label")) or _as_str(lock.get("agent_label")) or ""
    model = _as_str(result.get("model_label")) or _as_str(lock.get("model_label")) or ""
    if agent and model:
        return agent, model
    overlay = lock.get("job_overlay")
    derived_a, derived_m = display_labels_from_overlay(
        overlay if isinstance(overlay, Mapping) else None
    )
    return agent or derived_a, model or derived_m


def _reasoning_effort_from_summary(summary: Mapping[str, object]) -> str:
    overlay = summary.get("job_overlay")
    effort = reasoning_effort_from_overlay(overlay if isinstance(overlay, Mapping) else None)
    if effort:
        return effort
    actors = summary.get("actors_summary")
    if not isinstance(actors, list):
        return ""
    found: list[str] = []
    for raw in actors:
        if not isinstance(raw, Mapping):
            continue
        item = reasoning_effort_from_profile(raw)
        if item:
            found.append(item)
    return join_display_names(found)


def _collect_suite_claims(
    summary: Mapping[str, object],
    refs: Sequence[Mapping[str, object]],
) -> tuple[list[str], list[str]]:
    """Return ``(current_run_ids, previous_run_ids)`` referenced by a suite summary."""
    current: list[str] = []
    seen_current: set[str] = set()
    previous: list[str] = []
    seen_prev: set[str] = set()

    def _add_current(raw: object) -> None:
        text = _as_str(raw)
        if text is None or text in seen_current:
            return
        seen_current.add(text)
        current.append(text)

    def _add_prev(raw: object) -> None:
        text = _as_str(raw)
        if text is None or text in seen_prev:
            return
        seen_prev.add(text)
        previous.append(text)

    def _add_prev_list(raw_prev: object) -> None:
        if not isinstance(raw_prev, list):
            return
        for item in raw_prev:
            if isinstance(item, Mapping):
                _add_prev(item.get("run_id"))

    for ref in refs:
        _add_current(ref.get("run_id"))
        extra = ref.get("attempt_run_ids")
        if isinstance(extra, list):
            for item in extra:
                _add_current(item)
        _add_prev_list(ref.get("previous"))

    raw_refs = summary.get("task_refs")
    if isinstance(raw_refs, list):
        for ref in raw_refs:
            if not isinstance(ref, Mapping):
                continue
            _add_current(ref.get("run_id"))
            extra = ref.get("attempt_run_ids")
            if isinstance(extra, list):
                for item in extra:
                    _add_current(item)
            _add_prev_list(ref.get("previous"))

    for key in ("tasks", "attempts"):
        rows = summary.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            _add_current(row.get("run_id"))
            _add_prev_list(row.get("previous"))

    return current, previous


def _first_run_id(
    summary: Mapping[str, object],
    refs: Sequence[Mapping[str, object]],
) -> str | None:
    for ref in refs:
        rid = _as_str(ref.get("run_id"))
        if rid is not None:
            return rid
        ids = ref.get("attempt_run_ids")
        if isinstance(ids, list):
            for item in ids:
                rid = _as_str(item)
                if rid is not None:
                    return rid
    attempts = summary.get("attempts")
    if isinstance(attempts, list):
        for row in attempts:
            if not isinstance(row, Mapping):
                continue
            rid = _as_str(row.get("run_id"))
            if rid is not None:
                return rid
    return None


def _default_suite_metrics_and_refs(
    summary: Mapping[str, object],
) -> tuple[dict[str, object], list[dict[str, object]]]:
    raw_metrics = summary.get("metrics")
    metrics: dict[str, object] = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
    raw_refs = summary.get("task_refs")
    if isinstance(raw_refs, list):
        refs = [dict(r) for r in raw_refs if isinstance(r, Mapping)]
    else:
        raw_tasks = summary.get("tasks")
        refs = (
            [dict(t) for t in raw_tasks if isinstance(t, Mapping)]
            if isinstance(raw_tasks, list)
            else []
        )
    return metrics, refs


def _portable_rel_path(dataset_root: Path, run_dir: Path, run_id: str) -> str:
    try:
        rel = run_dir.resolve(strict=False).relative_to(dataset_root.resolve(strict=False))
    except ValueError:
        return f".ageval/runs/{run_id}"
    text = rel.as_posix()
    if not text or text.startswith(".."):
        return f".ageval/runs/{run_id}"
    return text


def _build_attempt_params(
    dataset_root: Path,
    run_id: str,
    run_dir: Path,
    dir_mtime_ns: int,
    files_sig: str,
    *,
    attempt_id_hint: str | None = None,
    parse_trajectory_usage: bool = True,
) -> tuple[object, ...]:
    result_exists, result_doc = _read_json_dict(run_dir / RESULT_FILENAME)
    _lock_exists, lock_doc = _read_json_dict(run_dir / "lock.json")
    _summary_exists, summary_doc = _read_json_dict(run_dir / "summary.json")

    result: dict[str, object] = result_doc or {}
    lock: dict[str, object] = lock_doc or {}
    summary: dict[str, object] = summary_doc or {}
    has_result = 1 if (result_exists and result_doc is not None) else 0

    attempt_id = (
        _as_str(summary.get("attempt_id"))
        or _as_str(result.get("attempt_id"))
        or _as_str(attempt_id_hint)
        or run_id
    )
    task_id = _as_str(result.get("task_id")) or _as_str(lock.get("task_id"))
    dataset_id = _as_str(lock.get("dataset_id"))
    dataset_version = _as_str(lock.get("dataset_version"))
    lock_has_identity = 1 if (dataset_id is not None and dataset_version is not None) else 0

    raw_status = _as_str(result.get("status"))
    if raw_status is None:
        nested_res = summary.get("result")
        if isinstance(nested_res, Mapping):
            raw_status = _as_str(nested_res.get("status"))
    status = raw_status.upper() if raw_status is not None else None
    score = _as_float(result.get("score"))
    exit_code = _as_int(result.get("exit_code"))

    agent_label, model_label = _attempt_labels(lock, result)
    provider_label = (
        _as_str(lock.get("provider_label")) or _as_str(result.get("provider_label")) or ""
    )
    environment = _attempt_environment(lock, result)

    overlay_raw = lock.get("job_overlay")
    overlay: dict[str, object] | None = (
        dict(overlay_raw) if isinstance(overlay_raw, Mapping) else None
    )
    reasoning_effort = reasoning_effort_from_overlay(overlay) if overlay else ""
    overlays = overlay_paths_from_job_overlay(overlay) if overlay else []

    started_at, finished_at, duration_ms = _extract_attempt_timing(summary, result)

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    cost_usd: float | None = None
    nested_result = summary.get("result")
    for candidate in (
        summary.get("usage"),
        nested_result.get("usage") if isinstance(nested_result, Mapping) else None,
        result.get("usage"),
    ):
        if isinstance(candidate, Mapping):
            p, c, k, usd = _usage_numbers_from_mapping(candidate)
            if any(v is not None for v in (p, c, k, usd)):
                prompt_tokens, completion_tokens, cached_tokens, cost_usd = p, c, k, usd
                break
    usage_backfill_pending = 0
    if all(v is None for v in (prompt_tokens, completion_tokens, cached_tokens, cost_usd)):
        traj_path = run_dir / TRAJECTORY_FILENAME
        if parse_trajectory_usage:
            prompt_tokens, completion_tokens, cached_tokens, cost_usd = _usage_from_trajectory(
                traj_path
            )
        elif traj_path.is_file():
            usage_backfill_pending = 1

    fork_doc = fork_marker(result, summary)
    replay_doc = replay_marker(result, summary)
    is_replay = (
        1 if (isinstance(replay_doc, Mapping) and replay_doc.get("parent_attempt_id")) else 0
    )
    error_val = result.get("error")
    limit_name = _as_str(result.get("limit"))

    return (
        run_id,
        _portable_rel_path(dataset_root, run_dir, run_id),
        dir_mtime_ns,
        files_sig,
        has_result,
        attempt_id,
        task_id,
        dataset_id,
        dataset_version,
        status,
        score,
        exit_code,
        agent_label,
        model_label,
        provider_label,
        environment,
        reasoning_effort,
        started_at,
        finished_at,
        duration_ms,
        prompt_tokens,
        completion_tokens,
        cached_tokens,
        cost_usd,
        _json_dumps_or_none(error_val),
        limit_name,
        json.dumps(overlays, ensure_ascii=False, separators=(",", ":")),
        _json_dumps_or_none(overlay),
        _json_dumps_or_none(fork_doc),
        _json_dumps_or_none(replay_doc),
        is_replay,
        usage_backfill_pending,
        lock_has_identity,
        time.time_ns(),
    )


def _build_suite_params(
    dir_name: str,
    suite_dir: Path,
    dir_mtime_ns: int,
    files_sig: str,
    *,
    metrics_projector: SuiteMetricsProjector | None = None,
) -> tuple[tuple[object, ...], list[tuple[str, str, int]]] | None:
    summary_exists, summary_doc = _read_json_dict(suite_dir / "summary.json")
    progress_exists, progress_doc = _read_json_dict(suite_dir / "progress.json")

    if not summary_exists and not progress_exists:
        return None
    if not summary_exists and progress_doc is None:
        return None

    has_summary = 1 if summary_exists else 0
    has_progress = 1 if (progress_exists and progress_doc is not None) else 0
    summary_valid = 1 if (not summary_exists or summary_doc is not None) else 0

    if summary_exists and summary_doc is None:
        # Unreadable/corrupt summary.json: record tombstone so unchanged corrupt
        # files aren't re-parsed on every read; readers skip summary_valid=0.
        row = (
            dir_name,
            dir_name,
            dir_mtime_ns,
            files_sig,
            has_summary,
            has_progress,
            0,
            0,
            None,
            None,
            None,
            "",
            "",
            "",
            "",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            None,
            None,
            None,
            "[]",
            "[]",
            "[]",
            None,
            0,
            _json_dumps_or_none(progress_doc),
            None,
            None,
            "{}",
            time.time_ns(),
        )
        return row, []

    if summary_doc is not None:
        projected = 1 if metrics_projector is not None else 0
        if metrics_projector is not None:
            metrics_raw, refs_raw = metrics_projector(summary_doc)
            metrics: dict[str, object] = dict(metrics_raw)
            refs = [dict(r) for r in refs_raw]
        else:
            metrics, refs = _default_suite_metrics_and_refs(summary_doc)

        suite_run_id = _as_str(summary_doc.get("suite_run_id")) or dir_name
        dataset_id = _as_str(summary_doc.get("dataset_id"))
        dataset_version = _as_str(summary_doc.get("dataset_version"))
        status_raw = _as_str(summary_doc.get("status"))
        status = status_raw.lower() if status_raw is not None else None

        overlay_raw = summary_doc.get("job_overlay")
        overlay: dict[str, object] | None = (
            dict(overlay_raw) if isinstance(overlay_raw, Mapping) else None
        )
        derived_a, derived_m = display_labels_from_overlay(overlay)
        agent_label = derived_a or (_as_str(summary_doc.get("agent_label")) or "")
        model_label = derived_m or (_as_str(summary_doc.get("model_label")) or "")
        provider_label = _as_str(summary_doc.get("provider_label")) or ""
        reasoning_effort = _reasoning_effort_from_summary(summary_doc)
        environment = _environment_from_overlay(overlay)
        has_profiles = (
            isinstance(overlay, dict)
            and isinstance(overlay.get("agent_profiles"), Mapping)
            and bool(overlay.get("agent_profiles"))
        )
        has_overlay_axes = 1 if (environment is not None or has_profiles) else 0
        overlays = overlay_paths_from_job_overlay(overlay) if overlay else []

        created_at = _as_str(summary_doc.get("created_at"))
        duration = _as_str(summary_doc.get("duration"))
        n_attempts = _as_int(summary_doc.get("n_attempts"))
        exit_code = _as_int(summary_doc.get("exit_code"))
        pass_rate = _as_float(metrics.get("pass_rate"))
        mean_score = _as_float(metrics.get("mean_score"))
        n_tasks = _as_int(metrics.get("n_tasks")) or len(refs)
        n_pass = _as_int(metrics.get("n_pass")) or 0
        n_fail = _as_int(metrics.get("n_fail")) or 0
        n_error = _as_int(metrics.get("n_error")) or 0
        stored_progress = progress_doc if status in {"running", "cancelling"} else None
        planned_total = (
            _as_int(stored_progress.get("total")) if isinstance(stored_progress, Mapping) else None
        )
        trials_total = planned_total if (planned_total and planned_total > 0) else n_tasks

        usage_raw = metrics.get("usage")
        prompt_tokens, completion_tokens, cached_tokens, cost_usd = _usage_numbers_from_mapping(
            usage_raw if isinstance(usage_raw, Mapping) else None
        )

        current_claims, prev_claims = _collect_suite_claims(summary_doc, refs)
        claims_rows: list[tuple[str, str, int]] = [(dir_name, rid, 0) for rid in current_claims]
        claims_rows.extend((dir_name, rid, 1) for rid in prev_claims)

        note = _as_str(summary_doc.get("note"))
        first_rid = _first_run_id(summary_doc, refs)

        actors_raw = summary_doc.get("actors_summary")
        actors = (
            [dict(a) for a in actors_raw if isinstance(a, Mapping)]
            if isinstance(actors_raw, list)
            else []
        )
        plugins_raw = summary_doc.get("plugins")
        plugins = (
            [dict(p) for p in plugins_raw if isinstance(p, Mapping)]
            if isinstance(plugins_raw, list)
            else []
        )
        config_doc: dict[str, object] = {"actors_summary": actors}
        fp = _as_str(summary_doc.get("config_fingerprint"))
        if fp is not None:
            config_doc["config_fingerprint"] = fp
        if "config_homogeneous" in summary_doc:
            config_doc["config_homogeneous"] = bool(summary_doc.get("config_homogeneous"))
        if plugins:
            config_doc["plugins"] = plugins

        row = (
            dir_name,
            suite_run_id,
            dir_mtime_ns,
            files_sig,
            has_summary,
            has_progress,
            summary_valid,
            projected,
            dataset_id,
            dataset_version,
            status,
            agent_label,
            model_label,
            provider_label,
            reasoning_effort,
            environment,
            created_at,
            duration,
            n_attempts,
            exit_code,
            pass_rate,
            mean_score,
            n_tasks,
            trials_total,
            n_pass,
            n_fail,
            n_error,
            prompt_tokens,
            completion_tokens,
            cached_tokens,
            cost_usd,
            _json_dumps_or_none(metrics),
            json.dumps(refs, ensure_ascii=False, separators=(",", ":")),
            json.dumps(current_claims, ensure_ascii=False, separators=(",", ":")),
            json.dumps(overlays, ensure_ascii=False, separators=(",", ":")),
            _json_dumps_or_none(overlay),
            has_overlay_axes,
            _json_dumps_or_none(stored_progress),
            note,
            first_rid,
            json.dumps(config_doc, ensure_ascii=False, separators=(",", ":")),
            time.time_ns(),
        )
        return row, claims_rows

    # Progress-only in-flight suite (no summary.json yet)
    assert progress_doc is not None
    suite_run_id = _as_str(progress_doc.get("suite_run_id")) or dir_name
    dataset_id = _as_str(progress_doc.get("dataset_id"))
    dataset_version = _as_str(progress_doc.get("dataset_version"))
    total = _as_int(progress_doc.get("total")) or 0
    status_raw = _as_str(progress_doc.get("status")) or "running"
    created_at = _as_str(progress_doc.get("updated_at"))
    n_attempts = _as_int(progress_doc.get("n_attempts"))
    row = (
        dir_name,
        suite_run_id,
        dir_mtime_ns,
        files_sig,
        0,
        1,
        1,
        1,
        dataset_id,
        dataset_version,
        status_raw,
        "",
        "",
        "",
        "",
        None,
        created_at,
        None,
        n_attempts,
        None,
        None,
        None,
        total,
        total,
        0,
        0,
        0,
        None,
        None,
        None,
        None,
        None,
        "[]",
        "[]",
        "[]",
        None,
        0,
        _json_dumps_or_none(progress_doc),
        "suite in progress",
        None,
        "{}",
        time.time_ns(),
    )
    return row, []


def _row_to_attempt(row: tuple[object, ...]) -> IndexedAttempt:
    overlays_list = _json_loads_list(row[26] if isinstance(row[26], str) else None)
    return IndexedAttempt(
        run_id=str(row[0]),
        rel_path=str(row[1]),
        dir_mtime_ns=int(row[2]) if isinstance(row[2], int) else 0,
        files_sig=str(row[3]),
        has_result=bool(row[4]),
        attempt_id=str(row[5]) if isinstance(row[5], str) else None,
        task_id=str(row[6]) if isinstance(row[6], str) else None,
        dataset_id=str(row[7]) if isinstance(row[7], str) else None,
        dataset_version=str(row[8]) if isinstance(row[8], str) else None,
        status=str(row[9]) if isinstance(row[9], str) else None,
        score=float(row[10]) if isinstance(row[10], int | float) else None,
        exit_code=int(row[11]) if isinstance(row[11], int) else None,
        agent_label=str(row[12] or ""),
        model_label=str(row[13] or ""),
        provider_label=str(row[14] or ""),
        environment=str(row[15]) if isinstance(row[15], str) else None,
        reasoning_effort=str(row[16] or ""),
        started_at=str(row[17]) if isinstance(row[17], str) else None,
        finished_at=str(row[18]) if isinstance(row[18], str) else None,
        duration_ms=float(row[19]) if isinstance(row[19], int | float) else None,
        prompt_tokens=int(row[20]) if isinstance(row[20], int) else None,
        completion_tokens=int(row[21]) if isinstance(row[21], int) else None,
        cached_tokens=int(row[22]) if isinstance(row[22], int) else None,
        cost_usd=float(row[23]) if isinstance(row[23], int | float) else None,
        error=_json_loads_any(row[24] if isinstance(row[24], str) else None),
        limit_name=str(row[25]) if isinstance(row[25], str) else None,
        overlays=tuple(str(item) for item in overlays_list if isinstance(item, str)),
        job_overlay=_json_loads_dict(row[27] if isinstance(row[27], str) else None),
        fork=_json_loads_dict(row[28] if isinstance(row[28], str) else None),
        replay=_json_loads_dict(row[29] if isinstance(row[29], str) else None),
        lock_has_identity=bool(row[32]),
    )


def _row_to_suite(row: tuple[object, ...]) -> IndexedSuite:
    refs_raw = _json_loads_list(row[32] if isinstance(row[32], str) else None)
    refs = [dict(r) for r in refs_raw if isinstance(r, dict)]
    claimed_raw = _json_loads_list(row[33] if isinstance(row[33], str) else None)
    overlays_raw = _json_loads_list(row[34] if isinstance(row[34], str) else None)
    config = _json_loads_dict(row[40] if isinstance(row[40], str) else None) or {}
    actors_raw = config.get("actors_summary")
    actors = (
        [dict(a) for a in actors_raw if isinstance(a, dict)] if isinstance(actors_raw, list) else []
    )
    plugins_raw = config.get("plugins")
    plugins = (
        [dict(p) for p in plugins_raw if isinstance(p, dict)]
        if isinstance(plugins_raw, list)
        else []
    )
    fp = _as_str(config.get("config_fingerprint"))
    hom = config.get("config_homogeneous")
    config_homogeneous = bool(hom) if isinstance(hom, bool) else None
    return IndexedSuite(
        dir_name=str(row[0]),
        suite_run_id=str(row[1]),
        dir_mtime_ns=int(row[2]) if isinstance(row[2], int) else 0,
        files_sig=str(row[3]),
        has_summary=bool(row[4]),
        has_progress=bool(row[5]),
        summary_valid=bool(row[6]),
        metrics_projected=bool(row[7]),
        dataset_id=str(row[8]) if isinstance(row[8], str) else None,
        dataset_version=str(row[9]) if isinstance(row[9], str) else None,
        status=str(row[10]) if isinstance(row[10], str) else None,
        agent_label=str(row[11] or ""),
        model_label=str(row[12] or ""),
        provider_label=str(row[13] or ""),
        reasoning_effort=str(row[14] or ""),
        environment=str(row[15]) if isinstance(row[15], str) else None,
        created_at=str(row[16]) if isinstance(row[16], str) else None,
        duration=str(row[17]) if isinstance(row[17], str) else None,
        n_attempts=int(row[18]) if isinstance(row[18], int) else None,
        exit_code=int(row[19]) if isinstance(row[19], int) else None,
        pass_rate=float(row[20]) if isinstance(row[20], int | float) else None,
        mean_score=float(row[21]) if isinstance(row[21], int | float) else None,
        n_tasks=int(row[22]) if isinstance(row[22], int) else 0,
        n_pass=int(row[24]) if isinstance(row[24], int) else 0,
        n_fail=int(row[25]) if isinstance(row[25], int) else 0,
        n_error=int(row[26]) if isinstance(row[26], int) else 0,
        prompt_tokens=int(row[27]) if isinstance(row[27], int) else None,
        completion_tokens=int(row[28]) if isinstance(row[28], int) else None,
        cached_tokens=int(row[29]) if isinstance(row[29], int) else None,
        cost_usd=float(row[30]) if isinstance(row[30], int | float) else None,
        metrics=_json_loads_dict(row[31] if isinstance(row[31], str) else None),
        task_refs=refs,
        claimed_run_ids=tuple(str(x) for x in claimed_raw if isinstance(x, str)),
        overlays=tuple(str(x) for x in overlays_raw if isinstance(x, str)),
        job_overlay=_json_loads_dict(row[35] if isinstance(row[35], str) else None),
        progress=_json_loads_dict(row[37] if isinstance(row[37], str) else None),
        note=str(row[38]) if isinstance(row[38], str) else None,
        first_run_id=str(row[39]) if isinstance(row[39], str) else None,
        actors_summary=actors,
        config_fingerprint=fp,
        config_homogeneous=config_homogeneous,
        plugins=plugins,
    )


def _remove_db_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        target = Path(f"{db_path}{suffix}")
        with contextlib.suppress(OSError):
            target.unlink()


def _tasks_root_name(dataset_root: Path, manifest: object = None) -> str:
    raw = getattr(manifest, "tasks_root", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if manifest is None:
        with contextlib.suppress(ConfigError):
            loaded = load_dataset_manifest(dataset_root)
            if loaded.tasks_root:
                return loaded.tasks_root
    return "tasks"


def _scan_attempt_dirs_on_disk(
    dataset_root: Path,
    *,
    manifest: object = None,
) -> dict[str, tuple[Path, int]]:
    """Return ``{run_id: (run_dir, dir_mtime_ns)}`` using fast ``os.scandir``."""
    found: dict[str, tuple[Path, int]] = {}

    def _scan_runs_dir(runs_dir: Path) -> None:
        if not runs_dir.is_dir():
            return
        try:
            with os.scandir(runs_dir) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if not entry.is_dir():
                            continue
                        safe_id_segment(entry.name, field="run_id")
                        st = entry.stat()
                    except (OSError, ConfigError):
                        continue
                    if entry.name not in found:
                        found[entry.name] = (Path(entry.path), st.st_mtime_ns)
        except OSError:
            return

    _scan_runs_dir(default_runs_root(dataset_root))
    tasks_dir = dataset_root / _tasks_root_name(dataset_root, manifest=manifest)
    if tasks_dir.is_dir():
        try:
            with os.scandir(tasks_dir) as task_entries:
                for task_entry in task_entries:
                    if task_entry.name.startswith("."):
                        continue
                    try:
                        if not task_entry.is_dir():
                            continue
                    except OSError:
                        continue
                    _scan_runs_dir(default_runs_root(Path(task_entry.path)))
        except OSError:
            pass
    return found


def _scan_suite_dirs_on_disk(dataset_root: Path) -> dict[str, tuple[Path, int]]:
    """Return ``{dir_name: (suite_dir, dir_mtime_ns)}`` using fast ``os.scandir``."""
    found: dict[str, tuple[Path, int]] = {}
    suites_root = default_suite_runs_root(dataset_root)
    if not suites_root.is_dir():
        return found
    try:
        with os.scandir(suites_root) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                    safe_id_segment(entry.name, field="job_id")
                    st = entry.stat()
                except (OSError, ConfigError):
                    continue
                found[entry.name] = (Path(entry.path), st.st_mtime_ns)
    except OSError:
        return found
    return found


class EvidenceIndex:
    """Rebuildable stdlib-sqlite3 (WAL) summary index for one dataset root."""

    def __init__(self, dataset_root: Path | str) -> None:
        self.dataset_root = Path(dataset_root).expanduser().resolve(strict=False)
        self.db_path = default_index_path(self.dataset_root)

    def _has_any_storage(self, *, manifest: object = None) -> bool:
        if self.db_path.is_file():
            return True
        if default_runs_root(self.dataset_root).is_dir():
            return True
        if default_suite_runs_root(self.dataset_root).is_dir():
            return True
        tasks_dir = self.dataset_root / _tasks_root_name(self.dataset_root, manifest=manifest)
        if tasks_dir.is_dir():
            try:
                with os.scandir(tasks_dir) as entries:
                    for entry in entries:
                        if entry.is_dir() and default_runs_root(Path(entry.path)).is_dir():
                            return True
            except OSError:
                return False
        return False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA temp_store=MEMORY")
            version_row = conn.execute("PRAGMA user_version").fetchone()
            version = int(version_row[0]) if version_row else 0
            if version != INDEX_SCHEMA_VERSION:
                prev_iso = conn.isolation_level
                conn.isolation_level = None
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        locked_row = conn.execute("PRAGMA user_version").fetchone()
                        locked_ver = int(locked_row[0]) if locked_row else 0
                        if locked_ver != INDEX_SCHEMA_VERSION:
                            for stmt in _DROP_STATEMENTS:
                                conn.execute(stmt)
                            for stmt in _DDL_STATEMENTS:
                                conn.execute(stmt)
                            conn.execute(f"PRAGMA user_version = {INDEX_SCHEMA_VERSION}")
                        conn.execute("COMMIT")
                    except sqlite3.Error:
                        with contextlib.suppress(sqlite3.Error):
                            conn.execute("ROLLBACK")
                        raise
                finally:
                    conn.isolation_level = prev_iso
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _run_with_recovery[T](self, fn: Callable[[sqlite3.Connection], T]) -> T:
        runs_dir = default_runs_root(self.dataset_root)
        state = _bg_state_for(self.db_path)
        with _BG_LOCK:
            if state.active_sqlite_ops == 0:
                before_runs_mtime = _dir_mtime_token(runs_dir)
                state.sqlite_op_matched_before = (
                    state.last_runs_mtime is not None and state.last_runs_mtime == before_runs_mtime
                )
            state.active_sqlite_ops += 1
        rebuilt = False
        last_exc: sqlite3.Error | None = None
        try:
            for attempt in range(4):
                try:
                    conn = self._connect()
                    with contextlib.closing(conn):
                        return fn(conn)
                except (sqlite3.IntegrityError, sqlite3.ProgrammingError):
                    raise
                except sqlite3.OperationalError as exc:
                    last_exc = exc
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < 3:
                        time.sleep(0.01 * (2**attempt))
                        continue
                    if not rebuilt and ("malformed" in msg or "not a database" in msg):
                        _remove_db_files(self.db_path)
                        rebuilt = True
                        continue
                    raise
                except sqlite3.DatabaseError as exc:
                    last_exc = exc
                    if rebuilt:
                        raise
                    _remove_db_files(self.db_path)
                    rebuilt = True
            if last_exc is not None:
                raise last_exc
            raise sqlite3.OperationalError
        finally:
            # SQLite WAL open/close creates and unlinks -shm/-wal inside .ageval/runs/,
            # bumping its directory mtime. Once the last overlapping SQLite op closes,
            # advance our cached mtime if no external change existed before entry.
            with _BG_LOCK:
                state.active_sqlite_ops = max(0, state.active_sqlite_ops - 1)
                if state.active_sqlite_ops == 0:
                    if state.sqlite_op_matched_before:
                        state.last_runs_mtime = _dir_mtime_token(runs_dir)
                    state.sqlite_op_matched_before = False

    # --- Write-through upserts & deletes ---

    def upsert_attempt(
        self,
        run_dir: Path | str,
        *,
        attempt_id: str | None = None,
    ) -> None:
        path = Path(run_dir).expanduser().resolve(strict=False)
        rid = path.name
        try:
            safe_id_segment(rid, field="run_id")
        except ConfigError:
            return
        if not path.is_dir():
            self.delete_attempt(rid)
            return
        try:
            dir_mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        sig = _attempt_files_sig(path, dir_mtime_ns)
        params = _build_attempt_params(
            self.dataset_root,
            rid,
            path,
            dir_mtime_ns,
            sig,
            attempt_id_hint=attempt_id,
        )

        def _op(conn: sqlite3.Connection) -> None:
            placeholders = ", ".join("?" for _ in params)
            with conn:
                conn.execute(
                    f"INSERT OR REPLACE INTO attempts ({_ATTEMPT_COLUMNS}) VALUES ({placeholders})",
                    params,
                )

        self._run_with_recovery(_op)

    def upsert_suite(
        self,
        suite_dir: Path | str,
        *,
        metrics_projector: SuiteMetricsProjector | None = None,
    ) -> None:
        path = Path(suite_dir).expanduser().resolve(strict=False)
        dir_name = path.name
        try:
            safe_id_segment(dir_name, field="job_id")
        except ConfigError:
            return
        if not path.is_dir():
            self.delete_suite(dir_name)
            return
        try:
            dir_mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        sig = _suite_files_sig(path, dir_mtime_ns)
        built = _build_suite_params(
            dir_name,
            path,
            dir_mtime_ns,
            sig,
            metrics_projector=metrics_projector,
        )
        if built is None:
            self.delete_suite(dir_name)
            return
        row_params, claims = built

        def _op(conn: sqlite3.Connection) -> None:
            placeholders = ", ".join("?" for _ in row_params)
            with conn:
                conn.execute(
                    f"INSERT OR REPLACE INTO suites ({_SUITE_COLUMNS}) VALUES ({placeholders})",
                    row_params,
                )
                conn.execute("DELETE FROM suite_run_claims WHERE suite_dir_name = ?", (dir_name,))
                if claims:
                    conn.executemany(
                        "INSERT OR IGNORE INTO suite_run_claims "
                        "(suite_dir_name, run_id, is_previous) VALUES (?, ?, ?)",
                        claims,
                    )

        self._run_with_recovery(_op)

    def delete_attempt(self, run_id: str) -> None:
        if not self.db_path.is_file():
            return

        def _op(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute("DELETE FROM attempts WHERE run_id = ?", (run_id,))

        self._run_with_recovery(_op)

    def delete_suite(self, dir_name: str) -> None:
        if not self.db_path.is_file():
            return

        def _op(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute("DELETE FROM suites WHERE dir_name = ?", (dir_name,))
                conn.execute("DELETE FROM suite_run_claims WHERE suite_dir_name = ?", (dir_name,))

        self._run_with_recovery(_op)

    # --- Incremental reconciliation (filesystem authority) ---

    def _read_sync_meta(self) -> tuple[str | None, str | None]:
        """Return ``(last_full_sync_ns, parent_dirs_sig)`` from ``index_meta``."""
        if not self.db_path.is_file():
            return None, None

        def _op(conn: sqlite3.Connection) -> tuple[str | None, str | None]:
            rows = conn.execute(
                "SELECT key, value FROM index_meta "
                "WHERE key IN ('last_full_sync_ns', 'parent_dirs_sig')"
            ).fetchall()
            meta = {str(r[0]): str(r[1]) for r in rows}
            return meta.get("last_full_sync_ns"), meta.get("parent_dirs_sig")

        return self._run_with_recovery(_op)

    def _write_sync_meta(self, *, parent_sig: str) -> None:
        if not self.db_path.is_file():
            return
        now_ns = str(time.time_ns())

        def _op(conn: sqlite3.Connection) -> None:
            with conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
                    [
                        ("last_full_sync_ns", now_ns),
                        ("parent_dirs_sig", parent_sig),
                    ],
                )

        self._run_with_recovery(_op)

    def _has_pending_usage_backfill(self) -> bool:
        if not self.db_path.is_file():
            return False

        def _op(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT 1 FROM attempts WHERE usage_backfill_pending = 1 LIMIT 1"
            ).fetchone()
            return row is not None

        return self._run_with_recovery(_op)

    def is_indexing(self) -> bool:
        """True while a background reconciliation or trajectory usage backfill is active."""
        state = _bg_state_for(self.db_path)
        with _BG_LOCK:
            if state.running:
                return True
        return False

    def wait_for_background(self, timeout: float = 5.0) -> bool:
        """Wait for any active background worker on this dataset to settle."""
        state = _bg_state_for(self.db_path)
        return state.done_event.wait(timeout=timeout)

    def backfill_pending_usage(self, *, batch_size: int = _USAGE_BACKFILL_BATCH_SIZE) -> int:
        """Parse deferred ``trajectory.jsonl`` usage for attempts flagged pending."""
        if not self.db_path.is_file():
            return 0
        size = max(1, int(batch_size))
        total_updated = 0
        attempted: set[tuple[str, str]] = set()

        while self.db_path.is_file():

            def _fetch(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
                rows = conn.execute(
                    "SELECT run_id, rel_path, files_sig FROM attempts "
                    "WHERE usage_backfill_pending = 1 LIMIT ?",
                    (size,),
                ).fetchall()
                return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]

            batch = self._run_with_recovery(_fetch)
            if not batch:
                break
            fresh_batch = [item for item in batch if (item[0], item[2]) not in attempted]
            if not fresh_batch:
                break

            updates: list[tuple[object, ...]] = []
            for run_id, rel_path, files_sig in fresh_batch:
                attempted.add((run_id, files_sig))
                run_dir = (self.dataset_root / rel_path).resolve(strict=False)
                p: int | None = None
                c: int | None = None
                k: int | None = None
                usd: float | None = None
                try:
                    run_dir.relative_to(self.dataset_root)
                except ValueError:
                    pass
                else:
                    p, c, k, usd = _usage_from_trajectory(run_dir / TRAJECTORY_FILENAME)
                updates.append((p, c, k, usd, run_id, files_sig))

            if not self.db_path.is_file():
                break

            def _apply(
                conn: sqlite3.Connection,
                params: list[tuple[object, ...]] = updates,
            ) -> None:
                with conn:
                    conn.executemany(
                        "UPDATE attempts "
                        "SET prompt_tokens = ?, completion_tokens = ?, cached_tokens = ?, "
                        "cost_usd = ?, usage_backfill_pending = 0 "
                        "WHERE run_id = ? AND files_sig = ?",
                        params,
                    )

            self._run_with_recovery(_apply)
            total_updated += len(updates)

        return total_updated

    def _schedule_background(
        self,
        *,
        run_sync: bool,
        manifest: object = None,
        metrics_projector: SuiteMetricsProjector | None = None,
    ) -> bool:
        """Start (or coalesce into) a single background worker thread per dataset."""
        state = _bg_state_for(self.db_path)
        with _BG_LOCK:
            if state.running:
                if run_sync:
                    state.resync_requested = True
                else:
                    state.backfill_requested = True
                return False
            state.running = True
            state.resync_requested = False
            state.backfill_requested = False
            state.done_event.clear()

        def _worker() -> None:
            need_sync = run_sync
            try:
                while True:
                    if need_sync and self._has_any_storage(manifest=manifest):
                        tasks_name = _tasks_root_name(self.dataset_root, manifest=manifest)
                        self.sync_suites(metrics_projector=metrics_projector)
                        self.sync_attempts(manifest=manifest, defer_trajectory_usage=True)
                        _runs_before, other_sig = _parent_dirs_sig(
                            self.dataset_root, tasks_root_name=tasks_name
                        )
                        self._write_sync_meta(parent_sig=other_sig)
                        runs_after, other_after = _parent_dirs_sig(
                            self.dataset_root, tasks_root_name=tasks_name
                        )
                        db_id = _db_file_identity(self.db_path)
                        with _BG_LOCK:
                            state.last_db_inode = db_id
                            state.last_runs_mtime = runs_after
                            state.last_other_sig = other_after
                            state.last_sync_mono = time.monotonic()
                    self.backfill_pending_usage()
                    with _BG_LOCK:
                        if state.resync_requested:
                            state.resync_requested = False
                            state.backfill_requested = False
                            need_sync = True
                            continue
                        if state.backfill_requested:
                            state.backfill_requested = False
                            need_sync = False
                            continue
                        return
            except Exception:  # noqa: BLE001 — background daemon must never wedge state
                return
            finally:
                with _BG_LOCK:
                    state.running = False
                    state.resync_requested = False
                    state.backfill_requested = False
                    state.done_event.set()

        thread = threading.Thread(
            target=_worker,
            name=f"ageval-index-bg-{self.dataset_root.name}",
            daemon=True,
        )
        thread.start()
        return True

    def sync_attempts(
        self,
        *,
        manifest: object = None,
        defer_trajectory_usage: bool = False,
    ) -> bool:
        """Reconcile Attempt directories into SQLite.

        Returns ``True`` when any attempts remain queued for trajectory usage backfill.
        """
        if not self._has_any_storage(manifest=manifest):
            return False
        on_disk = _scan_attempt_dirs_on_disk(self.dataset_root, manifest=manifest)
        if not on_disk and not self.db_path.is_file():
            return False

        def _op(conn: sqlite3.Connection) -> bool:
            existing: dict[str, str] = {
                str(r[0]): str(r[1])
                for r in conn.execute("SELECT run_id, files_sig FROM attempts").fetchall()
            }
            stale_ids = [rid for rid in existing if rid not in on_disk]
            to_upsert: list[tuple[object, ...]] = []
            for rid, (run_dir, dir_mtime_ns) in on_disk.items():
                sig = _attempt_files_sig(run_dir, dir_mtime_ns)
                if existing.get(rid) == sig:
                    continue
                to_upsert.append(
                    _build_attempt_params(
                        self.dataset_root,
                        rid,
                        run_dir,
                        dir_mtime_ns,
                        sig,
                        parse_trajectory_usage=not defer_trajectory_usage,
                    )
                )
            if stale_ids or to_upsert:
                with conn:
                    if stale_ids:
                        conn.executemany(
                            "DELETE FROM attempts WHERE run_id = ?",
                            [(rid,) for rid in stale_ids],
                        )
                    if to_upsert:
                        placeholders = ", ".join("?" for _ in to_upsert[0])
                        conn.executemany(
                            f"INSERT OR REPLACE INTO attempts ({_ATTEMPT_COLUMNS}) "
                            f"VALUES ({placeholders})",
                            to_upsert,
                        )
            pending_row = conn.execute(
                "SELECT 1 FROM attempts WHERE usage_backfill_pending = 1 LIMIT 1"
            ).fetchone()
            return pending_row is not None

        has_pending = self._run_with_recovery(_op)
        if has_pending and not defer_trajectory_usage:
            self.backfill_pending_usage()
            return False
        return has_pending

    def sync_suites(
        self,
        *,
        metrics_projector: SuiteMetricsProjector | None = None,
    ) -> None:
        on_disk = _scan_suite_dirs_on_disk(self.dataset_root)
        if not on_disk and not self.db_path.is_file():
            return
        require_projected = metrics_projector is not None

        def _op(conn: sqlite3.Connection) -> None:
            existing: dict[str, tuple[str, int]] = {
                str(r[0]): (str(r[1]), int(r[2]))
                for r in conn.execute(
                    "SELECT dir_name, files_sig, metrics_projected FROM suites"
                ).fetchall()
            }
            stale_dirs = [name for name in existing if name not in on_disk]
            to_upsert: list[tuple[object, ...]] = []
            claims_by_dir: dict[str, list[tuple[str, str, int]]] = {}
            for dir_name, (suite_dir, dir_mtime_ns) in on_disk.items():
                sig = _suite_files_sig(suite_dir, dir_mtime_ns)
                cached = existing.get(dir_name)
                if cached is not None and cached[0] == sig and (not require_projected or cached[1]):
                    continue
                built = _build_suite_params(
                    dir_name,
                    suite_dir,
                    dir_mtime_ns,
                    sig,
                    metrics_projector=metrics_projector,
                )
                if built is None:
                    if dir_name in existing:
                        stale_dirs.append(dir_name)
                    continue
                row_params, claims = built
                to_upsert.append(row_params)
                claims_by_dir[dir_name] = claims
            if not stale_dirs and not to_upsert:
                return
            with conn:
                if stale_dirs:
                    conn.executemany(
                        "DELETE FROM suites WHERE dir_name = ?",
                        [(name,) for name in stale_dirs],
                    )
                    conn.executemany(
                        "DELETE FROM suite_run_claims WHERE suite_dir_name = ?",
                        [(name,) for name in stale_dirs],
                    )
                if to_upsert:
                    placeholders = ", ".join("?" for _ in to_upsert[0])
                    conn.executemany(
                        f"INSERT OR REPLACE INTO suites ({_SUITE_COLUMNS}) VALUES ({placeholders})",
                        to_upsert,
                    )
                    for dir_name, claims in claims_by_dir.items():
                        conn.execute(
                            "DELETE FROM suite_run_claims WHERE suite_dir_name = ?",
                            (dir_name,),
                        )
                        if claims:
                            conn.executemany(
                                "INSERT OR IGNORE INTO suite_run_claims "
                                "(suite_dir_name, run_id, is_previous) VALUES (?, ?, ?)",
                                claims,
                            )

        self._run_with_recovery(_op)

    def sync(
        self,
        *,
        manifest: object = None,
        metrics_projector: SuiteMetricsProjector | None = None,
        defer_trajectory_usage: bool = False,
        warm_ttl_seconds: float | None = None,
        stale_while_revalidate: bool = False,
    ) -> SyncOutcome:
        if not self._has_any_storage(manifest=manifest):
            state = _bg_state_for(self.db_path)
            with _BG_LOCK:
                state.last_db_inode = None
                state.last_runs_mtime = None
                state.last_other_sig = None
                state.last_sync_mono = None
            return SyncOutcome()

        tasks_name = _tasks_root_name(self.dataset_root, manifest=manifest)
        runs_mtime, other_sig = _parent_dirs_sig(self.dataset_root, tasks_root_name=tasks_name)
        db_id = _db_file_identity(self.db_path)
        state = _bg_state_for(self.db_path)

        if warm_ttl_seconds is not None and db_id is not None:
            now_mono = time.monotonic()
            in_mem_warm = False
            in_mem_fresh = False
            with _BG_LOCK:
                if state.last_db_inode == db_id and state.last_sync_mono is not None:
                    in_mem_warm = True
                    if (
                        state.last_runs_mtime == runs_mtime
                        and state.last_other_sig == other_sig
                        and (now_mono - state.last_sync_mono) < warm_ttl_seconds
                    ):
                        in_mem_fresh = True
            if in_mem_fresh:
                return SyncOutcome(
                    indexing=self.is_indexing(),
                    ran_sync=False,
                    background_started=False,
                )
            if in_mem_warm and stale_while_revalidate:
                started = self._schedule_background(
                    run_sync=True,
                    manifest=manifest,
                    metrics_projector=metrics_projector,
                )
                return SyncOutcome(
                    indexing=self.is_indexing(),
                    ran_sync=False,
                    background_started=started,
                )
            if not in_mem_warm:
                last_sync_ns, stored_other_sig = self._read_sync_meta()
                if last_sync_ns is not None:
                    runs_after, other_after = _parent_dirs_sig(
                        self.dataset_root, tasks_root_name=tasks_name
                    )
                    try:
                        disk_age_ns = time.time_ns() - int(last_sync_ns)
                    except ValueError:
                        disk_age_ns = -1
                    ttl_ns = int(warm_ttl_seconds * 1_000_000_000)
                    fresh_on_disk = (
                        0 <= disk_age_ns < ttl_ns
                        and stored_other_sig == other_after
                        and not self._has_pending_usage_backfill()
                    )
                    with _BG_LOCK:
                        state.last_db_inode = db_id
                        state.last_runs_mtime = runs_after
                        state.last_other_sig = stored_other_sig
                        state.last_sync_mono = (
                            now_mono if fresh_on_disk else now_mono - warm_ttl_seconds
                        )
                    if stale_while_revalidate:
                        if fresh_on_disk:
                            return SyncOutcome(
                                indexing=self.is_indexing(),
                                ran_sync=False,
                                background_started=False,
                            )
                        started = self._schedule_background(
                            run_sync=True,
                            manifest=manifest,
                            metrics_projector=metrics_projector,
                        )
                        return SyncOutcome(
                            indexing=self.is_indexing(),
                            ran_sync=False,
                            background_started=started,
                        )

        self.sync_suites(metrics_projector=metrics_projector)
        has_pending = self.sync_attempts(
            manifest=manifest,
            defer_trajectory_usage=defer_trajectory_usage,
        )
        if self.db_path.is_file():
            _runs_before, other_before = _parent_dirs_sig(
                self.dataset_root, tasks_root_name=tasks_name
            )
            self._write_sync_meta(parent_sig=other_before)
            runs_after, other_after = _parent_dirs_sig(
                self.dataset_root, tasks_root_name=tasks_name
            )
            fresh_db_id = _db_file_identity(self.db_path)
            with _BG_LOCK:
                state.last_db_inode = fresh_db_id
                state.last_runs_mtime = runs_after
                state.last_other_sig = other_after
                state.last_sync_mono = time.monotonic()

        if defer_trajectory_usage and has_pending:
            started = self._schedule_background(
                run_sync=False,
                manifest=manifest,
                metrics_projector=metrics_projector,
            )
            return SyncOutcome(
                indexing=self.is_indexing() or started,
                ran_sync=True,
                background_started=started,
            )
        return SyncOutcome(
            indexing=self.is_indexing(),
            ran_sync=True,
            background_started=False,
        )

    # --- Point reconciliation (O(1) single-id checks without full directory walks) ---

    def _locate_attempt_dir(
        self,
        run_id: str,
        *,
        cached_rel_path: str | None = None,
        manifest: object = None,
    ) -> Path | None:
        primary = default_runs_root(self.dataset_root) / run_id
        if primary.is_dir():
            return primary
        if cached_rel_path:
            cached = (self.dataset_root / cached_rel_path).resolve(strict=False)
            try:
                cached.relative_to(self.dataset_root)
            except ValueError:
                cached = None
            if cached is not None and cached.is_dir():
                return cached
        tasks_dir = self.dataset_root / _tasks_root_name(self.dataset_root, manifest=manifest)
        if tasks_dir.is_dir():
            try:
                with os.scandir(tasks_dir) as entries:
                    for entry in entries:
                        if entry.name.startswith(".") or not entry.is_dir():
                            continue
                        cand = default_runs_root(Path(entry.path)) / run_id
                        if cand.is_dir():
                            return cand
            except OSError:
                return None
        return None

    def get_attempt(
        self,
        run_id: str,
        *,
        reconcile: bool = True,
        manifest: object = None,
    ) -> IndexedAttempt | None:
        try:
            rid = safe_id_segment(run_id, field="run_id")
        except ConfigError:
            return None
        if not self._has_any_storage(manifest=manifest):
            return None

        def _op(conn: sqlite3.Connection) -> IndexedAttempt | None:
            row = conn.execute(
                f"SELECT {_ATTEMPT_COLUMNS} FROM attempts WHERE run_id = ?",
                (rid,),
            ).fetchone()
            cached = _row_to_attempt(row) if row is not None else None
            if not reconcile:
                return cached
            run_dir = self._locate_attempt_dir(
                rid,
                cached_rel_path=cached.rel_path if cached is not None else None,
                manifest=manifest,
            )
            if run_dir is None:
                if cached is not None:
                    with conn:
                        conn.execute("DELETE FROM attempts WHERE run_id = ?", (rid,))
                return None
            try:
                dir_mtime_ns = run_dir.stat().st_mtime_ns
            except OSError:
                return cached
            sig = _attempt_files_sig(run_dir, dir_mtime_ns)
            if cached is not None and cached.files_sig == sig:
                return cached
            params = _build_attempt_params(self.dataset_root, rid, run_dir, dir_mtime_ns, sig)
            placeholders = ", ".join("?" for _ in params)
            with conn:
                conn.execute(
                    f"INSERT OR REPLACE INTO attempts ({_ATTEMPT_COLUMNS}) VALUES ({placeholders})",
                    params,
                )
            fresh = conn.execute(
                f"SELECT {_ATTEMPT_COLUMNS} FROM attempts WHERE run_id = ?",
                (rid,),
            ).fetchone()
            return _row_to_attempt(fresh) if fresh is not None else None

        return self._run_with_recovery(_op)

    def get_attempts_by_ids(
        self,
        run_ids: Sequence[str],
        *,
        reconcile: bool = True,
        manifest: object = None,
    ) -> dict[str, IndexedAttempt]:
        clean_ids: list[str] = []
        seen: set[str] = set()
        for raw in run_ids:
            try:
                rid = safe_id_segment(str(raw), field="run_id")
            except ConfigError:
                continue
            if rid not in seen:
                seen.add(rid)
                clean_ids.append(rid)
        if not clean_ids or not self._has_any_storage(manifest=manifest):
            return {}

        def _fetch_chunked(conn: sqlite3.Connection, ids: Sequence[str]) -> list[IndexedAttempt]:
            out: list[IndexedAttempt] = []
            for start in range(0, len(ids), _SQLITE_IN_CHUNK):
                batch = ids[start : start + _SQLITE_IN_CHUNK]
                placeholders = ", ".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT {_ATTEMPT_COLUMNS} FROM attempts WHERE run_id IN ({placeholders})",
                    batch,
                ).fetchall()
                out.extend(_row_to_attempt(r) for r in rows)
            return out

        def _op(conn: sqlite3.Connection) -> dict[str, IndexedAttempt]:
            cached_map: dict[str, IndexedAttempt] = {
                item.run_id: item for item in _fetch_chunked(conn, clean_ids)
            }
            if not reconcile:
                return cached_map

            to_delete: list[str] = []
            to_upsert: list[tuple[object, ...]] = []
            for rid in clean_ids:
                cached = cached_map.get(rid)
                run_dir = self._locate_attempt_dir(
                    rid,
                    cached_rel_path=cached.rel_path if cached is not None else None,
                    manifest=manifest,
                )
                if run_dir is None:
                    if cached is not None:
                        to_delete.append(rid)
                        cached_map.pop(rid, None)
                    continue
                try:
                    dir_mtime_ns = run_dir.stat().st_mtime_ns
                except OSError:
                    continue
                sig = _attempt_files_sig(run_dir, dir_mtime_ns)
                if cached is not None and cached.files_sig == sig:
                    continue
                to_upsert.append(
                    _build_attempt_params(self.dataset_root, rid, run_dir, dir_mtime_ns, sig)
                )
            if not to_delete and not to_upsert:
                return cached_map
            with conn:
                if to_delete:
                    conn.executemany(
                        "DELETE FROM attempts WHERE run_id = ?",
                        [(rid,) for rid in to_delete],
                    )
                if to_upsert:
                    ph = ", ".join("?" for _ in to_upsert[0])
                    conn.executemany(
                        f"INSERT OR REPLACE INTO attempts ({_ATTEMPT_COLUMNS}) VALUES ({ph})",
                        to_upsert,
                    )
            refreshed_ids = [str(p[0]) for p in to_upsert]
            if refreshed_ids:
                for item in _fetch_chunked(conn, refreshed_ids):
                    cached_map[item.run_id] = item
            return cached_map

        return self._run_with_recovery(_op)

    def get_suite(
        self,
        dir_name: str,
        *,
        reconcile: bool = True,
        metrics_projector: SuiteMetricsProjector | None = None,
    ) -> IndexedSuite | None:
        try:
            name = safe_id_segment(dir_name, field="job_id")
        except ConfigError:
            return None
        suite_dir = default_suite_runs_root(self.dataset_root) / name
        if not suite_dir.is_dir() and not self.db_path.is_file():
            return None
        require_projected = metrics_projector is not None

        def _op(conn: sqlite3.Connection) -> IndexedSuite | None:
            row = conn.execute(
                f"SELECT {_SUITE_COLUMNS} FROM suites WHERE dir_name = ?",
                (name,),
            ).fetchone()
            cached = _row_to_suite(row) if row is not None else None
            if not reconcile:
                return cached
            if not suite_dir.is_dir():
                if cached is not None:
                    with conn:
                        conn.execute("DELETE FROM suites WHERE dir_name = ?", (name,))
                        conn.execute(
                            "DELETE FROM suite_run_claims WHERE suite_dir_name = ?",
                            (name,),
                        )
                return None
            try:
                dir_mtime_ns = suite_dir.stat().st_mtime_ns
            except OSError:
                return cached
            sig = _suite_files_sig(suite_dir, dir_mtime_ns)
            if (
                cached is not None
                and cached.files_sig == sig
                and (not require_projected or cached.metrics_projected)
            ):
                return cached
            built = _build_suite_params(
                name,
                suite_dir,
                dir_mtime_ns,
                sig,
                metrics_projector=metrics_projector,
            )
            if built is None:
                if cached is not None:
                    with conn:
                        conn.execute("DELETE FROM suites WHERE dir_name = ?", (name,))
                        conn.execute(
                            "DELETE FROM suite_run_claims WHERE suite_dir_name = ?",
                            (name,),
                        )
                return None
            row_params, claims = built
            ph = ", ".join("?" for _ in row_params)
            with conn:
                conn.execute(
                    f"INSERT OR REPLACE INTO suites ({_SUITE_COLUMNS}) VALUES ({ph})",
                    row_params,
                )
                conn.execute("DELETE FROM suite_run_claims WHERE suite_dir_name = ?", (name,))
                if claims:
                    conn.executemany(
                        "INSERT OR IGNORE INTO suite_run_claims "
                        "(suite_dir_name, run_id, is_previous) VALUES (?, ?, ?)",
                        claims,
                    )
            fresh = conn.execute(
                f"SELECT {_SUITE_COLUMNS} FROM suites WHERE dir_name = ?",
                (name,),
            ).fetchone()
            return _row_to_suite(fresh) if fresh is not None else None

        return self._run_with_recovery(_op)

    # --- Indexed queries ---

    def list_suites(
        self,
        *,
        sync: bool = True,
        metrics_projector: SuiteMetricsProjector | None = None,
        dataset_id: str | None = None,
        summary_only: bool = False,
        include_task_refs: bool = True,
    ) -> list[IndexedSuite]:
        if sync:
            self.sync_suites(metrics_projector=metrics_projector)
        if not self.db_path.is_file():
            return []

        columns = _SUITE_COLUMNS if include_task_refs else _SUITE_COLUMNS_NO_REFS

        def _op(conn: sqlite3.Connection) -> list[IndexedSuite]:
            clauses: list[str] = ["summary_valid = 1"]
            args: list[object] = []
            if summary_only:
                clauses.append("has_summary = 1")
            if dataset_id is not None:
                clauses.append("dataset_id = ?")
                args.append(dataset_id)
            where = " WHERE " + " AND ".join(clauses)
            rows = conn.execute(
                f"SELECT {columns} FROM suites{where} ORDER BY dir_name DESC",
                args,
            ).fetchall()
            return [_row_to_suite(r) for r in rows]

        return self._run_with_recovery(_op)

    def list_attempts(
        self,
        *,
        sync: bool = True,
        manifest: object = None,
        has_result: bool | None = None,
    ) -> list[IndexedAttempt]:
        if sync:
            self.sync_attempts(manifest=manifest)
        if not self.db_path.is_file():
            return []

        def _op(conn: sqlite3.Connection) -> list[IndexedAttempt]:
            if has_result is None:
                rows = conn.execute(
                    f"SELECT {_ATTEMPT_COLUMNS} FROM attempts "
                    "ORDER BY COALESCE(started_at, run_id) DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT {_ATTEMPT_COLUMNS} FROM attempts WHERE has_result = ? "
                    "ORDER BY COALESCE(started_at, run_id) DESC",
                    (1 if has_result else 0,),
                ).fetchall()
            return [_row_to_attempt(r) for r in rows]

        return self._run_with_recovery(_op)

    def list_unclaimed_attempts(
        self,
        *,
        sync: bool = True,
        manifest: object = None,
        metrics_projector: SuiteMetricsProjector | None = None,
    ) -> list[IndexedAttempt]:
        """Sealed Attempts not claimed by any suite (``has_result = 1``)."""
        if sync:
            self.sync(manifest=manifest, metrics_projector=metrics_projector)
        if not self.db_path.is_file():
            return []

        def _op(conn: sqlite3.Connection) -> list[IndexedAttempt]:
            rows = conn.execute(
                f"SELECT {_ATTEMPT_COLUMNS} FROM attempts a "
                "WHERE a.has_result = 1 "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM suite_run_claims c "
                "  JOIN suites s ON s.dir_name = c.suite_dir_name "
                "  WHERE c.run_id = a.run_id AND c.is_previous = 0 AND s.summary_valid = 1"
                ") "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM suites s "
                "  WHERE s.summary_valid = 1 "
                "  AND (s.suite_run_id = a.run_id OR s.dir_name = a.run_id)"
                ") "
                "ORDER BY COALESCE(a.started_at, a.run_id) DESC"
            ).fetchall()
            return [_row_to_attempt(r) for r in rows]

        return self._run_with_recovery(_op)

    def query_jobs(
        self,
        *,
        sync: bool = True,
        manifest: object = None,
        metrics_projector: SuiteMetricsProjector | None = None,
        page: int | None = None,
        page_size: int = DEFAULT_JOB_PAGE_SIZE,
        kind: str | None = None,
        source: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        q: str | None = None,
        sort: str | None = None,
        direction: str | None = None,
        include_task_refs: bool = False,
        include_facets: bool = False,
    ) -> JobsQueryPage:
        """Filter, sort, count, and optionally paginate suites + unclaimed attempts in SQLite."""
        if sync:
            self.sync(manifest=manifest, metrics_projector=metrics_projector)
        empty_facets = JobFacets(kind=(), source=(), agent=(), model=())
        if not self.db_path.is_file():
            size = min(MAX_JOB_PAGE_SIZE, max(1, page_size)) if page is not None else None
            return JobsQueryPage(
                rows=[],
                total=0,
                page=1 if page is not None else None,
                page_size=size,
                finished_suites=0,
                facets=empty_facets,
            )

        clauses: list[str] = []
        args: list[object] = []

        kind_clean = (kind or "").strip().lower()
        if kind_clean in {"suite", "single"}:
            clauses.append("row_kind = ?")
            args.append(kind_clean)

        source_clean = (source or "").strip()
        if source_clean and source_clean != "all":
            clauses.append("row_kind = 'single' AND task_id = ?")
            args.append(source_clean)

        agent_clean = (agent or "").strip()
        if agent_clean and agent_clean != "all":
            clauses.append("agent_label = ?")
            args.append(agent_clean)

        model_clean = (model or "").strip()
        if model_clean and model_clean != "all":
            clauses.append("model_label = ?")
            args.append(model_clean)

        q_clean = (q or "").strip().lower()
        if q_clean:
            pattern = f"%{_escape_like(q_clean)}%"
            clauses.append(
                "("
                "LOWER(job_id) LIKE ? ESCAPE '\\' "
                "OR LOWER(display_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(task_id) LIKE ? ESCAPE '\\' "
                "OR LOWER(dataset_id) LIKE ? ESCAPE '\\' "
                "OR LOWER(CASE WHEN dataset_id != '' AND dataset_version != '' "
                "THEN dataset_id || '@' || dataset_version ELSE dataset_id END) LIKE ? ESCAPE '\\' "
                "OR LOWER(agent_label) LIKE ? ESCAPE '\\' "
                "OR LOWER(model_label) LIKE ? ESCAPE '\\' "
                "OR LOWER(COALESCE(environment, '')) LIKE ? ESCAPE '\\' "
                "OR LOWER(row_kind) LIKE ? ESCAPE '\\'"
                ")"
            )
            args.extend([pattern] * 9)

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sort_clean = (sort or "").strip()
        dir_clean = (direction or "").strip().lower()
        if sort_clean in _JOB_SORT_SQL and dir_clean in {"asc", "desc"}:
            asc_sql, desc_sql = _JOB_SORT_SQL[sort_clean]
            order_sql = asc_sql if dir_clean == "asc" else desc_sql
        elif sort_clean in _JOB_SORT_SQL:
            order_sql = _JOB_SORT_SQL[sort_clean][1]
        else:
            order_sql = "COALESCE(started, job_id) DESC, job_id DESC"

        suite_cols = _SUITE_COLUMNS if include_task_refs else _SUITE_COLUMNS_NO_REFS

        def _op(conn: sqlite3.Connection) -> JobsQueryPage:
            count_row = conn.execute(
                f"{_UNIFIED_JOBS_CTE} "
                "SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN row_kind = 'suite' "
                "AND status_lower NOT IN ('running', 'cancelling') THEN 1 ELSE 0 END), 0) "
                f"FROM unified_jobs{where_sql}",
                args,
            ).fetchone()
            total = int(count_row[0]) if count_row and count_row[0] is not None else 0
            finished_suites = int(count_row[1]) if count_row and count_row[1] is not None else 0

            current_page: int | None = None
            resolved_size: int | None = None
            key_sql = (
                f"{_UNIFIED_JOBS_CTE} "
                f"SELECT row_kind, row_key FROM unified_jobs{where_sql} "
                f"ORDER BY {order_sql}"
            )
            key_args = list(args)
            if page is not None:
                resolved_size = min(MAX_JOB_PAGE_SIZE, max(1, page_size))
                total_pages = max(1, (total + resolved_size - 1) // resolved_size) if total else 1
                current_page = min(max(1, page), total_pages)
                offset = (current_page - 1) * resolved_size
                key_sql += " LIMIT ? OFFSET ?"
                key_args.extend([resolved_size, offset])

            key_rows = conn.execute(key_sql, key_args).fetchall()
            suite_keys = [str(r[1]) for r in key_rows if r[0] == "suite"]
            attempt_keys = [str(r[1]) for r in key_rows if r[0] == "single"]

            suites_by_key: dict[str, IndexedSuite] = {}
            for start in range(0, len(suite_keys), _SQLITE_IN_CHUNK):
                batch = suite_keys[start : start + _SQLITE_IN_CHUNK]
                ph = ", ".join("?" for _ in batch)
                for row in conn.execute(
                    f"SELECT {suite_cols} FROM suites WHERE dir_name IN ({ph})",
                    batch,
                ).fetchall():
                    item = _row_to_suite(row)
                    suites_by_key[item.dir_name] = item

            attempts_by_key: dict[str, IndexedAttempt] = {}
            for start in range(0, len(attempt_keys), _SQLITE_IN_CHUNK):
                batch = attempt_keys[start : start + _SQLITE_IN_CHUNK]
                ph = ", ".join("?" for _ in batch)
                for row in conn.execute(
                    f"SELECT {_ATTEMPT_COLUMNS} FROM attempts WHERE run_id IN ({ph})",
                    batch,
                ).fetchall():
                    item = _row_to_attempt(row)
                    attempts_by_key[item.run_id] = item

            ordered_rows: list[IndexedSuite | IndexedAttempt] = []
            for row_kind, row_key in key_rows:
                key_s = str(row_key)
                if row_kind == "suite":
                    suite_item = suites_by_key.get(key_s)
                    if suite_item is not None:
                        ordered_rows.append(suite_item)
                else:
                    attempt_item = attempts_by_key.get(key_s)
                    if attempt_item is not None:
                        ordered_rows.append(attempt_item)

            facets = empty_facets
            if include_facets:
                facet_rows = conn.execute(
                    f"{_UNIFIED_JOBS_CTE} "
                    "SELECT 'kind', row_kind FROM unified_jobs GROUP BY row_kind "
                    "UNION ALL "
                    "SELECT 'source', task_id FROM unified_jobs "
                    "WHERE row_kind = 'single' AND task_id != '' GROUP BY task_id "
                    "UNION ALL "
                    "SELECT 'agent', agent_label FROM unified_jobs "
                    "WHERE agent_label != '' GROUP BY agent_label "
                    "UNION ALL "
                    "SELECT 'model', model_label FROM unified_jobs "
                    "WHERE model_label != '' GROUP BY model_label"
                ).fetchall()
                buckets: dict[str, list[str]] = {
                    "kind": [],
                    "source": [],
                    "agent": [],
                    "model": [],
                }
                for bucket, val in facet_rows:
                    b_str = str(bucket)
                    v_str = str(val or "").strip()
                    if b_str in buckets and v_str:
                        buckets[b_str].append(v_str)
                facets = JobFacets(
                    kind=tuple(sorted(buckets["kind"])),
                    source=tuple(sorted(buckets["source"])),
                    agent=tuple(sorted(buckets["agent"])),
                    model=tuple(sorted(buckets["model"])),
                )

            return JobsQueryPage(
                rows=ordered_rows,
                total=total,
                page=current_page,
                page_size=resolved_size,
                finished_suites=finished_suites,
                facets=facets,
            )

        return self._run_with_recovery(_op)

    def suites_claiming_run(
        self,
        run_id: str,
        *,
        exclude: str | None = None,
        sync: bool = True,
    ) -> list[str]:
        if sync:
            self.sync_suites()
        if not self.db_path.is_file():
            return []

        def _op(conn: sqlite3.Connection) -> list[str]:
            if exclude is not None:
                rows = conn.execute(
                    "SELECT DISTINCT c.suite_dir_name FROM suite_run_claims c "
                    "JOIN suites s ON s.dir_name = c.suite_dir_name "
                    "WHERE c.run_id = ? AND c.suite_dir_name != ? "
                    "AND s.has_summary = 1 AND s.summary_valid = 1 "
                    "ORDER BY c.suite_dir_name ASC",
                    (run_id, exclude),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT DISTINCT c.suite_dir_name FROM suite_run_claims c "
                    "JOIN suites s ON s.dir_name = c.suite_dir_name "
                    "WHERE c.run_id = ? AND s.has_summary = 1 AND s.summary_valid = 1 "
                    "ORDER BY c.suite_dir_name ASC",
                    (run_id,),
                ).fetchall()
            return [str(r[0]) for r in rows]

        return self._run_with_recovery(_op)


def upsert_attempt_for_dir(
    run_dir: Path | str,
    *,
    dataset_root: Path | str | None = None,
    attempt_id: str | None = None,
) -> None:
    """Best-effort write-through upsert for an Attempt directory.

    Never raises on SQLite/OS failures so canonical file writes stay authoritative.
    """
    inferred = infer_dataset_root(run_dir, dataset_root=dataset_root)
    if inferred is None:
        return
    with contextlib.suppress(sqlite3.Error, OSError):
        EvidenceIndex(inferred).upsert_attempt(
            run_dir,
            attempt_id=attempt_id,
        )


def upsert_suite_for_dir(
    dataset_root: Path | str,
    suite_dir: Path | str,
    *,
    metrics_projector: SuiteMetricsProjector | None = None,
) -> None:
    """Best-effort write-through upsert for a Suite directory."""
    with contextlib.suppress(sqlite3.Error, OSError):
        EvidenceIndex(dataset_root).upsert_suite(
            suite_dir,
            metrics_projector=metrics_projector,
        )
