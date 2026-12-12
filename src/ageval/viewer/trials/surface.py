"""Tabs and thin trial meta reader for the local viewer."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ageval.evidence.attempt_record import has_attempt_result, read_attempt_result
from ageval.evidence.fork_cuts import fork_marker
from ageval.evidence.identity import dataset_identity, dataset_ref
from ageval.evidence.projection import build_trial_projection, is_canonical_projection
from ageval.evidence.replay_input import replay_marker
from ageval.evidence.trajectory import TRAJECTORY_FILENAME
from ageval.evidence.usage import observational_bag
from ageval.viewer.jobs import duration_label, environment_kind, phase_timing, started_at
from ageval.viewer.trials.paths import _read_json_object


def _has_any_file(path: Path) -> bool:
    if not path.exists():
        return False
    if path.is_file():
        return True
    try:
        for p in path.rglob("*"):
            if p.is_file():
                return True
    except OSError:
        return False
    return False


def _available_tabs(evidence: Path) -> list[str]:
    tabs: list[str] = []
    if (evidence / TRAJECTORY_FILENAME).is_file():
        tabs.append("trajectory")
    if (evidence / "agent").is_dir() and _has_any_file(evidence / "agent"):
        tabs.append("agent")
    if (
        _has_any_file(evidence / "evaluation")
        or _has_any_file(evidence / "eval_staging")
        or has_attempt_result(evidence)
    ):
        tabs.append("verifier")
    art_candidates = [
        evidence / "harness",
        evidence / "artifacts",
        evidence / "agent" / "artifacts",
    ]
    try:
        if any(_has_any_file(p) for p in art_candidates):
            tabs.append("artifacts")
    except OSError:
        pass
    if (evidence / "lock.json").is_file():
        tabs.append("lock")
    if (
        (evidence / "effects.jsonl").is_file()
        or (evidence / "cleanup.json").is_file()
        or (evidence / "summary.json").is_file()
        or (evidence / "agent.json").is_file()
        or (evidence / "harness.json").is_file()
    ):
        tabs.append("runtime")
    return tabs


def _trial_meta_from_evidence(
    evidence: Path,
    *,
    run_id: str,
    task_id: str | None,
    suite_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read trial display metadata from canonical ``summary.projection`` (legacy fallback)."""
    result = read_attempt_result(evidence) or {}
    summary = _read_json_object(evidence / "summary.json") or {}
    lock = _read_json_object(evidence / "lock.json") or {}
    suite_row = suite_row or {}

    did, ver = dataset_identity(lock, location=str(evidence / "lock.json"))
    ref = dataset_ref(did, ver)

    status = suite_row.get("status") or result.get("status") or summary.get("status") or None
    if isinstance(status, str):
        status = status.upper()
    score = suite_row.get("score")
    if score is None:
        score = result.get("score")
    if score is None:
        score = summary.get("score")
    raw_result = summary.get("result")
    nested = raw_result if isinstance(raw_result, dict) else {}
    error = (
        suite_row.get("error") or result.get("error") or nested.get("error") or summary.get("error")
    )
    limit = suite_row.get("limit")
    if limit is None:
        limit = result.get("limit")
    if limit is None:
        limit = nested.get("limit")
    if limit is None:
        limit = summary.get("limit")
    locked_task = lock.get("task_id") if isinstance(lock.get("task_id"), str) else None

    timing = phase_timing(summary) or phase_timing(suite_row)
    raw_proj = summary.get("projection")
    if is_canonical_projection(raw_proj):
        proj: Mapping[str, object] = raw_proj
    else:
        proj = build_trial_projection(
            evidence,
            result=result or nested,
            phase_timing=timing,
            lock=lock,
        )

    actors_raw = proj.get("actors")
    actors = list(actors_raw) if isinstance(actors_raw, list) else []
    duration = (
        proj.get("duration") if isinstance(proj.get("duration"), str) else duration_label(timing)
    )
    started = proj.get("started") if isinstance(proj.get("started"), str) else started_at(timing)
    env = (
        proj.get("environment")
        if isinstance(proj.get("environment"), str)
        else environment_kind(lock, result)
    )
    prov = lock.get("provenance") if isinstance(lock.get("provenance"), dict) else None

    return {
        "trial_id": run_id,
        "run_id": run_id,
        "task_id": task_id or locked_task or suite_row.get("task_id"),
        "status": status,
        "score": score,
        "reward": score,
        "error": error,
        "limit": limit,
        "exit_code": suite_row.get("exit_code") or result.get("exit_code"),
        "duration": duration,
        "started": started,
        "phase_timing": dict(timing) if isinstance(timing, Mapping) else None,
        "usage": proj.get("usage"),
        "token_timing": proj.get("token_timing"),
        "check_counts": proj.get("check_counts"),
        "trajectory_counts": proj.get("trajectory_counts"),
        "evidence_relpath": None,  # filled by caller
        "has_evidence": True,
        "available_tabs": _available_tabs(evidence),
        "agent_invocations": (
            result["agent_invocations"]
            if "agent_invocations" in result
            else summary.get("agent_invocations")
        ),
        "harness_kind": result.get("harness_kind") or summary.get("harness_kind"),
        "framework": proj.get("framework"),
        "environment": env,
        "actors": actors,
        "agent_label": proj.get("agent_label"),
        "model_label": proj.get("model_label"),
        "fork": fork_marker(result, summary),
        "replay": replay_marker(result, summary),
        "executor_kind": proj.get("executor_kind"),
        "profiles": actors,
        "provenance": prov,
        "upstream_url": proj.get("upstream_url"),
        "upstream_name": proj.get("upstream_name"),
        "upstream_ref": proj.get("upstream_ref"),
        "note": None,
        "extra": observational_bag(summary.get("extra")),
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
    }
