"""Attempt resume resolution, lock diff recording, verdict archiving, and recovery pruning.

Extracted from ``ageval.application.run`` so recovery lifecycle policy is
cohesive and independently testable.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ageval.application.attempt_runtime import EXIT_ERROR, write_result
from ageval.application.lock_diff import lock_diff
from ageval.attempt.recover import (
    find_recoverable_invoke_attempt,
    find_unsealed_attempt,
    load_activity,
    new_nonce,
    write_attempt_header,
)
from ageval.config.model import LockedTaskConfig
from ageval.evaluation.bind import AttemptResult, bind_result
from ageval.evidence.attempt_record import archive_sealed_verdict, read_attempt_result
from ageval.evidence.checkpoints import prune_recovery_bundle, prune_recovery_state
from ageval.evidence.locators import default_runs_root
from ageval.evidence.redaction import redact_and_assert
from ageval.evidence.store import ACTIVITY_LOG_REL, AttemptEvidenceStore
from ageval.evidence.trajectory import TRAJECTORY_FILENAME
from ageval.model.errors import is_recoverable_agent_invoke_result

logger = logging.getLogger(__name__)


@dataclass
class ResumePlan:
    activity: Any = None
    header: Any = None
    attempt_id: str | None = None
    refused: tuple[int, AttemptResult] | None = None
    # The settled result document a continuation archives before re-sealing.
    prior_result: dict[str, object] | None = None


def locate_resume(
    dataset_root: Path,
    *,
    lock_digest: str,
    task_id: str,
    attempt_index: int,
    resume_attempt_id: str | None,
    suite_run_id: str | None,
    recover_unsealed: bool,
    resume_recorded_invoke_error: bool = False,
) -> ResumePlan:
    """Resolve an explicit ``--resume`` target or an unsealed/recoverable suite Attempt."""
    if resume_attempt_id:
        return _locate_explicit_resume(
            dataset_root,
            resume_attempt_id=resume_attempt_id,
            task_id=task_id,
        )
    if recover_unsealed and suite_run_id:
        return _locate_suite_recovery(
            dataset_root,
            lock_digest=lock_digest,
            task_id=task_id,
            attempt_index=attempt_index,
            suite_run_id=suite_run_id,
            resume_recorded_invoke_error=resume_recorded_invoke_error,
        )
    return ResumePlan()


def _locate_explicit_resume(
    dataset_root: Path,
    *,
    resume_attempt_id: str,
    task_id: str,
) -> ResumePlan:
    attempt_dir = default_runs_root(dataset_root) / resume_attempt_id
    evidence_rel = f".ageval/runs/{resume_attempt_id}"
    if not attempt_dir.is_dir():
        return ResumePlan(
            refused=refused_plain(
                kind="local",
                evidence_path=evidence_rel,
                title="activity_log_missing",
                message=f"no Attempt directory {resume_attempt_id}",
            )
        )
    result = read_attempt_result(attempt_dir)
    if result is not None and not (attempt_dir / ACTIVITY_LOG_REL).is_file():
        return ResumePlan(
            refused=refused_plain(
                kind="local",
                evidence_path=evidence_rel,
                title="activity_log_missing",
                message="result.json has no recovery activity",
            )
        )
    activity = load_activity(attempt_dir)
    header = activity.header()
    if header is None and not activity.corrupt:
        return ResumePlan(
            refused=refused_plain(
                kind="local",
                evidence_path=evidence_rel,
                title="activity_log_missing",
                message="activity.jsonl has no attempt header",
            )
        )
    if header is not None and header.payload.get("task_id") not in {None, task_id}:
        return ResumePlan(
            refused=refused_plain(
                kind=str(header.payload.get("environment_kind") or "local"),
                evidence_path=evidence_rel,
                title="activity_log_missing",
                message="Attempt task_id does not match --task",
            )
        )
    return ResumePlan(
        activity=activity,
        header=header,
        attempt_id=resume_attempt_id,
        prior_result=dict(result) if result is not None else None,
    )


def _locate_suite_recovery(
    dataset_root: Path,
    *,
    lock_digest: str,
    task_id: str,
    attempt_index: int,
    suite_run_id: str,
    resume_recorded_invoke_error: bool,
) -> ResumePlan:
    found = find_unsealed_attempt(
        dataset_root,
        suite_run_id=suite_run_id,
        task_id=task_id,
        attempt_index=attempt_index,
        digest=lock_digest,
    )
    if found is None and resume_recorded_invoke_error:
        found = find_recoverable_invoke_attempt(
            dataset_root,
            suite_run_id=suite_run_id,
            task_id=task_id,
            attempt_index=attempt_index,
            digest=lock_digest,
        )
    if found is None:
        return ResumePlan()
    activity = load_activity(found)
    return ResumePlan(activity=activity, header=activity.header(), attempt_id=found.name)


def record_resume(
    evidence: AttemptEvidenceStore,
    activity: Any,
    resumed: ResumePlan,
    lock_doc: Mapping[str, object],
) -> dict[str, Any] | None:
    """Compute lock_diff, archive any prior settled verdict, and append a resume record."""
    if resumed.activity is None:
        return None
    header = resumed.header
    original = str(header.payload.get("locked_config_digest") or "") if header is not None else ""
    doc: dict[str, object] = {
        "locked_config_digest": original,
        "resumed_under_digest": lock_doc["digest"],
        "lock_changed": bool(original) and original != lock_doc["digest"],
        "lock_diff": None,
    }
    try:
        old_lock = json.loads((evidence.root / "lock.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        doc["lock_diff_error"] = "lock_summary_missing"
    except (json.JSONDecodeError, UnicodeDecodeError):
        doc["lock_diff_error"] = "lock_summary_invalid"
    except OSError:
        doc["lock_diff_error"] = "lock_summary_unreadable"
    else:
        if isinstance(old_lock, dict):
            doc["lock_diff"] = lock_diff(old_lock, lock_doc)
        else:
            doc["lock_diff_error"] = "lock_summary_invalid"
    doc = redact_and_assert(doc, extra_sentinels=evidence.sentinels)
    prior = resumed.prior_result
    if prior is not None:
        archived = archive_sealed_verdict(evidence.root)
        doc.update(
            previous_status=str(prior.get("status") or ""),
            archived_result=archived["archived_result"],
            archived_trajectory=archived["archived_trajectory"],
        )
    if doc["lock_changed"]:
        logger.warning("Resuming with a changed lock; differences are recorded in result.resume")
    if not activity.corrupt:
        activity.append(
            request_id=f"resume_{len(activity.records) + 1}",
            kind="resume",
            status="completed",
            payload=doc,
        )
    return doc


def open_fresh_activity(
    evidence: AttemptEvidenceStore,
    *,
    lock: LockedTaskConfig,
    run_id: str,
    trial_id: str,
    attempt_id: str,
    attempt_index: int,
    suite_run_id: str | None,
) -> Any:
    """Open a new ``activity.jsonl`` and write its Attempt header if absent."""
    from ageval.evidence.activity_log import ActivityLog

    log = ActivityLog.open(evidence.root / ACTIVITY_LOG_REL, sentinels=tuple(evidence.sentinels))
    if log.header() is None and not log.corrupt:
        write_attempt_header(
            log,
            run_id=run_id,
            trial_id=trial_id,
            attempt_id=attempt_id,
            task_id=lock.task_id,
            attempt_index=attempt_index,
            suite_run_id=suite_run_id,
            digest=lock.digest,
            environment_kind=str(lock.environment),
            nonce=new_nonce(),
        )
    return log


def prune_settled_recovery(
    attempt_dir: Path,
    *,
    keep_workspace: bool,
    keep_recovery_state: bool,
) -> None:
    """Drop recovery files only after the display archive is sealed.

    Interrupted Attempts keep ``activity.jsonl`` and ``checkpoints/`` so
    ``--resume`` works without ``--keep-recovery-state``. ``state/`` is
    environment probe state and follows ``--keep-workspace``.
    """
    settled = (attempt_dir / TRAJECTORY_FILENAME).is_file() and (
        attempt_dir / "result.json"
    ).is_file()
    if not settled:
        return
    if not keep_recovery_state and not _keeps_recoverable_invoke_bundle(attempt_dir):
        prune_recovery_bundle(attempt_dir)
    if not keep_workspace:
        prune_recovery_state(attempt_dir)


def _keeps_recoverable_invoke_bundle(attempt_dir: Path) -> bool:
    result = read_attempt_result(attempt_dir)
    return result is not None and is_recoverable_agent_invoke_result(result)


def refused_plain(
    *,
    kind: str,
    evidence_path: str,
    title: str,
    message: str,
) -> tuple[int, AttemptResult]:
    from ageval.evaluation.error_record import error_record

    result = bind_result(
        evaluator_raw=None,
        kind=kind,
        evidence_path=evidence_path,
        error=error_record(phase="run", title=title, message=message),
    )
    return EXIT_ERROR, result


def refused_result(
    evidence: AttemptEvidenceStore,
    *,
    kind: str,
    title: str,
    message: str,
) -> tuple[int, AttemptResult]:
    return refused_plain(
        kind=kind,
        evidence_path=evidence.locator,
        title=title,
        message=message,
    )


def seal_recovery_error(
    evidence: AttemptEvidenceStore,
    *,
    kind: str,
    phase: str,
    title: str,
    message: str,
    resume: Mapping[str, object] | None = None,
) -> tuple[int, AttemptResult]:
    from ageval.evaluation.error_record import error_record

    result = bind_result(
        evaluator_raw=None,
        kind=kind,
        evidence_path=evidence.locator,
        error=error_record(phase=phase, title=title, message=message),
        resume=resume,
    )
    evidence.write_summary({"result": result.as_dict(), "facts": []})
    write_result(evidence, result)
    return EXIT_ERROR, result
