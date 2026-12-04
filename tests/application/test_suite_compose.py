"""Compose a suite-run from existing sealed Attempts (no Agent re-run).

Sharded / per-task invocations leave Attempts without a suite parent; this
covers building the suite document from evidence, slot assignment, and the
fail-closed guards (dataset identity, per-task config homogeneity, slot budget).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ageval.application.suite.compose import compose_suite_from_attempts
from ageval.config.errors import ConfigError

REPO = Path(__file__).resolve().parents[2]
SUITE = REPO / "tests" / "fixtures" / "datasets" / "suite-min"


def _copy_fixture(tmp_path: Path) -> Path:
    db = tmp_path / "db"
    db.mkdir()
    for item in SUITE.iterdir():
        if item.name == ".ageval":
            continue
        target = db / item.name
        (shutil.copytree if item.is_dir() else shutil.copyfile)(item, target)
    return db


def _attempt(
    db: Path,
    run_id: str,
    task_id: str,
    status: str,
    *,
    digest: str | None = None,
    dataset_id: str = "test/suite-min",
    version: str = "0.1.0",
) -> Path:
    run = db / ".ageval" / "runs" / run_id
    run.mkdir(parents=True)
    (run / "lock.json").write_text(
        json.dumps(
            {
                "format": "ageval.lock/1",
                "dataset_id": dataset_id,
                "dataset_version": version,
                "task_id": task_id,
                "digest": digest or f"sha256:{task_id}-cfg",
            }
        )
    )
    (run / "result.json").write_text(
        json.dumps(
            {
                "status": status,
                "score": 1.0 if status == "PASS" else 0.0,
                "metrics": {"hidden_passed": 1},
                "evidence_path": f".ageval/runs/{run_id}",
                "error": None if status != "ERROR" else {"title": "agent_invoke_failed"},
            }
        )
    )
    (run / "summary.json").write_text(
        json.dumps(
            {
                "attempt_id": run_id,
                "run_id": run_id,
                "phase_timing": {},
                "facts": {},
            }
        )
    )
    (run / "trajectory.jsonl").write_text("")
    return run


def test_compose_builds_suite_from_existing_attempts(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")
    _attempt(db, "attempt_a2", "alpha", "FAIL")
    _attempt(db, "attempt_b1", "beta", "PASS")

    out = compose_suite_from_attempts(db)

    assert out["status"] == "complete"
    assert out["n_attempts"] == 2
    assert out["task_ids"] == ["alpha", "beta"]
    assert out["n_attempts_selected"] == 3
    summary = json.loads(Path(out["summary_path"]).read_text())
    assert summary["schema"] == "ageval.suite.summary/1"
    assert summary["status"] == "complete"
    refs = {r["task_id"]: r for r in summary["task_refs"]}
    assert refs["alpha"]["attempt_run_ids"] == ["attempt_a1", "attempt_a2"]
    assert refs["beta"]["attempt_run_ids"] == ["attempt_b1"]
    assert (Path(out["summary_path"]).parent / "progress.json").is_file()
    assert (Path(out["summary_path"]).parent / "compose-provenance.json").is_file()


def test_compose_dry_run_writes_nothing(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")

    out = compose_suite_from_attempts(db, dry_run=True)

    assert out["dry_run"] is True
    assert not (db / ".ageval" / "suite-runs").exists()


def test_compose_explicit_selection_and_status_filter(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")
    _attempt(db, "attempt_a2", "alpha", "ERROR")
    _attempt(db, "attempt_b1", "beta", "PASS")

    out = compose_suite_from_attempts(db, run_ids=["attempt_a1", "attempt_a2"], statuses=["PASS"])

    assert out["n_attempts_selected"] == 1
    assert out["task_ids"] == ["alpha"]
    assert {s["reason"] for s in out["skipped"]} == {"status filter"}


def test_compose_rejects_mixed_config_for_same_task(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS", digest="sha256:cfg-one")
    _attempt(db, "attempt_a2", "alpha", "PASS", digest="sha256:cfg-two")

    with pytest.raises(ConfigError) as exc:
        compose_suite_from_attempts(db)
    assert "heterogeneous" in str(exc.value) or "multiple lock digests" in str(exc.value)


def test_compose_rejects_dataset_mismatch(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS", dataset_id="other/dataset")

    with pytest.raises(ConfigError) as exc:
        compose_suite_from_attempts(db)
    assert "mismatch" in str(exc.value).lower()


def test_compose_rejects_slot_overflow(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")
    _attempt(db, "attempt_a2", "alpha", "PASS")

    with pytest.raises(ConfigError):
        compose_suite_from_attempts(db, n_attempts=1)


def test_compose_explicit_suite_run_id(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")

    out = compose_suite_from_attempts(db, suite_run_id="deadbeef")

    assert out["suite_run_id"] == "deadbeef"
    assert Path(out["summary_path"]).parent.name == "deadbeef"


def test_compose_derived_shard_merge_markers(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path)
    _attempt(db, "attempt_a1", "alpha", "PASS")
    first = compose_suite_from_attempts(db, suite_run_id="shard001")
    _attempt(db, "attempt_b1", "beta", "PASS")

    out = compose_suite_from_attempts(
        db,
        suite_run_id="merged01",
        derived_name="lh-recovery-litellm",
        source_summaries=[Path(first["summary_path"])],
    )

    suite_dir = Path(out["summary_path"]).parent
    summary = json.loads((suite_dir / "summary.json").read_text())
    assert summary["amended"] is True
    assert summary["derived"]["kind"] == "shard-merge"
    assert summary["derived"]["sources"] == ["shard001"]
    manifest = json.loads((suite_dir / "merge-manifest.json").read_text())
    assert manifest["attempt_immutable"] is True
    assert manifest["sources"][0]["suite"] == "shard001"
    assert len(manifest["sources"][0]["summary_sha256"]) == 64
    assert (suite_dir / "sources" / "shard001.json").is_file()
