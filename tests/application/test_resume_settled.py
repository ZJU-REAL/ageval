"""Settled Attempts resume in place: locate, archive, and suite-slot refresh."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ageval.application.recovery import ResumePlan, locate_resume
from ageval.application.suite.refresh import refresh_suite_slots
from ageval.attempt.recover import write_attempt_header
from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.attempt_record import archive_sealed_verdict

_DIGEST = "digest-a"


def _seal(
    root: Path,
    *,
    attempt: str,
    status: str = "PASS",
    digest: str = _DIGEST,
    with_activity: bool = True,
    with_trajectory: bool = True,
) -> Path:
    attempt_dir = root / ".ageval" / "runs" / attempt
    if with_activity:
        log = ActivityLog.open(attempt_dir / "activity.jsonl")
        write_attempt_header(
            log,
            run_id=attempt,
            trial_id=attempt,
            attempt_id=attempt,
            task_id="alpha",
            attempt_index=0,
            suite_run_id=None,
            digest=digest,
            environment_kind="local",
            nonce="nce_test",
        )
    else:
        attempt_dir.mkdir(parents=True, exist_ok=True)
    doc = {"status": status, "score": 1.0 if status == "PASS" else 0.0, "error": None}
    (attempt_dir / "result.json").write_text(json.dumps(doc), encoding="utf-8")
    if with_trajectory:
        (attempt_dir / "trajectory.jsonl").write_text('{"role":"assistant"}\n', encoding="utf-8")
    return attempt_dir


def _locate(root: Path, attempt: str, *, lock_digest: str = _DIGEST) -> ResumePlan:
    return locate_resume(
        root,
        lock_digest=lock_digest,
        task_id="alpha",
        attempt_index=0,
        resume_attempt_id=attempt,
        suite_run_id=None,
        recover_unsealed=False,
    )


def test_sealed_pass_resumes_with_prior_result(tmp_path: Path) -> None:
    _seal(tmp_path, attempt="att_pass", status="PASS")
    plan = _locate(tmp_path, "att_pass")
    assert plan.refused is None
    assert plan.attempt_id == "att_pass"
    assert plan.prior_result == {
        "status": "PASS",
        "score": 1.0,
        "error": None,
    }


def test_settled_without_activity_is_missing(tmp_path: Path) -> None:
    _seal(tmp_path, attempt="att_bare", with_activity=False)
    plan = _locate(tmp_path, "att_bare")
    assert plan.refused is not None
    error = plan.refused[1].error
    assert error is not None
    assert error["title"] == "activity_log_missing"


def test_digest_mismatch_accepted_without_flag(tmp_path: Path) -> None:
    _seal(tmp_path, attempt="att_dig", digest="old-digest")
    plan = _locate(tmp_path, "att_dig", lock_digest="new-digest")
    assert plan.refused is None
    assert plan.attempt_id == "att_dig"
    assert plan.header.payload["locked_config_digest"] == "old-digest"


def test_archive_moves_verdict_to_next_free_index(tmp_path: Path) -> None:
    attempt = _seal(tmp_path, attempt="att_arch")
    first = archive_sealed_verdict(attempt)
    assert first["index"] == 1
    assert first["archived_result"] == "result.sealed-1.json"
    assert first["archived_trajectory"] == "trajectory.sealed-1.jsonl"
    assert (attempt / "result.sealed-1.json").is_file()
    assert (attempt / "trajectory.sealed-1.jsonl").is_file()
    assert not (attempt / "result.json").exists()
    assert not (attempt / "trajectory.jsonl").exists()

    # A fresh seal then a second archive never overwrites the first.
    (attempt / "result.json").write_text('{"status":"FAIL"}', encoding="utf-8")
    second = archive_sealed_verdict(attempt)
    assert second["index"] == 2
    assert second["archived_trajectory"] is None
    assert (attempt / "result.sealed-1.json").is_file()
    assert (attempt / "result.sealed-2.json").is_file()


def _suite_summary(run_id: str, status: str) -> dict[str, object]:
    exit_code = {"PASS": 0, "FAIL": 1}.get(status, 2)
    row = {
        "task_id": "alpha",
        "attempt_index": 0,
        "run_id": run_id,
        "status": status,
        "score": 1.0 if status == "PASS" else 0.0,
        "exit_code": exit_code,
        "metrics": {},
        "error": None,
        "phase": "terminal",
        "fork": False,
        "replay": False,
        "digest": _DIGEST,
    }
    return {
        "schema": "ageval.suite.summary/1",
        "suite_run_id": "suite1",
        "dataset_id": "d",
        "dataset_version": "1",
        "task_ids": ["alpha"],
        "n_attempts": 1,
        "attempts": [row],
        "tasks": [dict(row, n=1, c=1 if status == "PASS" else 0)],
        "counts": {
            "pass": 1 if status == "PASS" else 0,
            "fail": 1 if status == "FAIL" else 0,
            "error": 0,
            "skipped": 0,
        },
        "metrics": {"n_attempts": 1},
        "exit_code": exit_code,
        "created_at": "2026-01-01T00:00:00Z",
    }


def test_refresh_suite_slot_reflects_new_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ageval.evidence.index as index_mod
    from ageval.application.local_jobs.scanning import suite_metrics_projector
    from ageval.evidence.attempt_record import write_attempt_result
    from ageval.evidence.index import EvidenceIndex
    from ageval.viewer import jobs

    attempt = _seal(tmp_path, attempt="att_slot", status="FAIL")
    (attempt / "lock.json").write_text(json.dumps({"digest": _DIGEST}), encoding="utf-8")
    suite_dir = tmp_path / ".ageval" / "suite-runs" / "suite1"
    suite_dir.mkdir(parents=True)
    summary_path = suite_dir / "summary.json"
    summary_path.write_text(json.dumps(_suite_summary("att_slot", "FAIL")), encoding="utf-8")

    # Re-seal the Attempt as PASS, then refresh the slot that names it.
    write_attempt_result(attempt, {"status": "PASS", "score": 1.0, "error": None})
    refreshed = refresh_suite_slots(tmp_path, "att_slot")
    assert refreshed == ["suite1"]
    out = json.loads(summary_path.read_text(encoding="utf-8"))
    assert out["attempts"][0]["status"] == "PASS"
    assert out["attempts"][0]["run_id"] == "att_slot"
    assert out["counts"]["pass"] == 1
    assert out["counts"]["fail"] == 0
    assert out["exit_code"] == 0
    assert out["created_at"] == "2026-01-01T00:00:00Z"

    # Derived SQLite index must be immediately warm with refreshed metrics.
    idx = EvidenceIndex(tmp_path)
    indexed = idx.get_suite("suite1", reconcile=False)
    assert indexed is not None
    assert indexed.metrics_projected is True
    assert indexed.n_pass == 1
    assert indexed.n_fail == 0
    assert indexed.exit_code == 0

    reads: list[Path] = []
    real_read = index_mod._read_json_dict

    def _spy(path: Path) -> tuple[bool, dict[str, object] | None]:
        reads.append(path)
        return real_read(path)

    monkeypatch.setattr(index_mod, "_read_json_dict", _spy)
    idx.sync_suites(metrics_projector=suite_metrics_projector)
    listed = jobs.list_jobs(tmp_path)
    assert reads == []
    assert listed["count"] == 1
    assert listed["items"][0]["job_id"] == "suite1"
    assert listed["items"][0]["metrics"]["n_pass"] == 1


def test_refresh_skips_unrelated_and_live_suites(tmp_path: Path) -> None:
    attempt = _seal(tmp_path, attempt="att_slot", status="PASS")
    (attempt / "lock.json").write_text(json.dumps({"digest": _DIGEST}), encoding="utf-8")
    suites = tmp_path / ".ageval" / "suite-runs"
    other = suites / "other"
    other.mkdir(parents=True)
    (other / "summary.json").write_text(
        json.dumps(_suite_summary("att_else", "PASS")), encoding="utf-8"
    )
    live = suites / "live"
    live.mkdir(parents=True)
    live_doc = _suite_summary("att_slot", "FAIL")
    live_doc["status"] = "running"
    (live / "summary.json").write_text(json.dumps(live_doc), encoding="utf-8")

    assert refresh_suite_slots(tmp_path, "att_slot") == []
    assert json.loads((live / "summary.json").read_text())["attempts"][0]["status"] == "FAIL"
