"""Attempt result binding — the barrier between running and judging.

The Agent finishing is not a verdict. ``status`` is PASS or FAIL only when
the evaluator says so. A phase failure is ERROR. Timeout text is not a verdict.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ageval.evaluation.error_record import error_record

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_ERROR = "ERROR"
_VERDICTS = frozenset({STATUS_PASS, STATUS_FAIL})


@dataclass(frozen=True, slots=True)
class AttemptResult:
    """Flat Attempt result written to evidence and printed by the CLI."""

    status: str  # PASS | FAIL | ERROR
    score: float | None
    metrics: Mapping[str, Any]
    error: Mapping[str, Any] | None
    cleanup_warning: str | None
    evidence_path: str
    # Which box ran this Attempt, and which of its capabilities were used.
    kind: str
    capabilities_used: tuple[str, ...] = ()
    agent_invocations: int = 0
    gold_materialized_at: str = "evaluate"
    # Result.logs locates the Attempt evidence root; never a score input.
    logs: str | None = None
    # Run-phase limits key that was enforced, or None.
    limit: str | None = None
    facts: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    fork: Mapping[str, Any] | None = None
    replay: Mapping[str, Any] | None = None
    # Set when a settled Attempt was resumed: prior verdict archive + lock provenance.
    resume: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "agent_invocations": self.agent_invocations,
            "capabilities_used": list(self.capabilities_used),
            "cleanup_warning": self.cleanup_warning,
            "error": dict(self.error) if self.error else None,
            "evidence_path": self.evidence_path,
            "gold_materialized_at": self.gold_materialized_at,
            "kind": self.kind,
            "limit": self.limit,
            "logs": self.logs or self.evidence_path,
            "metrics": dict(self.metrics),
            "score": self.score,
            "status": self.status,
        }
        if self.fork:
            payload["fork"] = dict(self.fork)
        if self.replay:
            payload["replay"] = dict(self.replay)
        if self.resume:
            payload["resume"] = dict(self.resume)
        return payload


def bind_result(
    *,
    evaluator_raw: Mapping[str, Any] | None,
    kind: str,
    capabilities_used: Sequence[str] = (),
    agent_invocations: int = 0,
    evidence_path: str,
    cleanup_warning: str | None = None,
    error: Mapping[str, Any] | None = None,
    limit: str | None = None,
    logs: str | None = None,
    facts: Sequence[Mapping[str, Any]] = (),
    fork: Mapping[str, Any] | None = None,
    replay: Mapping[str, Any] | None = None,
    resume: Mapping[str, Any] | None = None,
    unevaluated: bool = False,
) -> AttemptResult:
    """Turn an evaluator verdict or a phase failure into the Attempt result.

    PASS and FAIL come only from the evaluator's ``status``. A phase failure,
    a missing verdict, or any other status is ERROR.
    """
    common: dict[str, Any] = {
        "cleanup_warning": cleanup_warning,
        "evidence_path": evidence_path,
        "kind": kind,
        "capabilities_used": tuple(capabilities_used),
        "agent_invocations": agent_invocations,
        "logs": logs if logs is not None else evidence_path,
        "limit": limit,
        "facts": tuple(facts),
        "fork": fork,
        "replay": replay,
        "resume": resume,
    }
    if error is not None:
        return AttemptResult(
            status=STATUS_ERROR,
            score=None,
            metrics={},
            error=_stored_error(error),
            **common,
        )
    if unevaluated:
        return AttemptResult(
            status=STATUS_ERROR,
            score=None,
            metrics={},
            error=error_record(
                phase="replay",
                title="not_evaluated",
                message="replay completion is not a verdict",
            ),
            **common,
        )
    if evaluator_raw is None:
        return AttemptResult(
            status=STATUS_ERROR,
            score=None,
            metrics={},
            error=error_record(
                phase="evaluate",
                title="evaluator_invalid_status",
                message="evaluator produced no verdict document",
            ),
            **common,
        )
    status = str(evaluator_raw.get("status") or "")
    if status not in _VERDICTS:
        return AttemptResult(
            status=STATUS_ERROR,
            score=None,
            metrics={},
            error=error_record(
                phase="evaluate",
                title="evaluator_invalid_status",
                message="evaluator_invalid_status",
            ),
            **common,
        )
    # Observational ``checks`` (if any) is not an input to the Attempt verdict.
    score = evaluator_raw.get("score")
    raw_metrics = evaluator_raw.get("metrics")
    return AttemptResult(
        status=status,
        score=float(score) if isinstance(score, int | float) else None,
        metrics=raw_metrics if isinstance(raw_metrics, dict) else {},
        error=None,
        **common,
    )


def _stored_error(error: Mapping[str, Any]) -> dict[str, Any]:
    phase = error.get("phase")
    title = error.get("title")
    message = error.get("message")
    return {
        "phase": phase if isinstance(phase, str) else None,
        "title": str(title or ""),
        "message": message if isinstance(message, str) else "",
    }
