"""Lock changes are descriptive evidence, not a resume admission rule."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from ageval.application.lock_diff import lock_diff
from ageval.application.run import _locate_resume, _record_resume
from ageval.attempt.recover import write_attempt_header
from ageval.evidence.activity import ActivityLog
from ageval.evidence.store import AttemptEvidenceStore


def _lock(**model: object) -> dict[str, Any]:
    return {
        "digest": "digest-old",
        "task_id": "alpha",
        "environment": "local",
        "job_overlay": {
            "agent_profiles": {
                "solver": {
                    "model": {"id": "provider/model-v1", "timeout": 300, **model},
                    "api_key": "OLD_API_KEY",
                }
            }
        },
    }


def _attempt(root: Path, *, sealed: bool = False) -> AttemptEvidenceStore:
    evidence = AttemptEvidenceStore(
        root=root / ".ageval" / "runs" / "att_test",
        attempt_id="att_test",
        run_id="att_test",
        dataset_root=root,
    )
    activity = ActivityLog.open(evidence.root / "activity.jsonl")
    write_attempt_header(
        activity,
        run_id="att_test",
        trial_id="att_test",
        attempt_id="att_test",
        task_id="alpha",
        attempt_index=0,
        suite_run_id="suite_test",
        digest="digest-old",
        environment_kind="local",
        nonce="nce_test",
    )
    evidence.write_lock_summary(_lock())
    if sealed:
        (evidence.root / "result.json").write_text('{"status":"FAIL"}', encoding="utf-8")
        (evidence.root / "trajectory.jsonl").write_text("{}\n", encoding="utf-8")
    return evidence


def _locate(root: Path, *, task: str = "alpha"):
    return _locate_resume(
        root,
        lock_digest="digest-new",
        task_id=task,
        attempt_index=0,
        resume_attempt_id="att_test",
        suite_run_id=None,
        recover_unsealed=False,
    )


def test_lock_diff_does_not_normalize_model_names() -> None:
    assert lock_diff(_lock(), _lock(id="other/model-alias")) == [
        {
            "op": "replace",
            "path": "/job_overlay/agent_profiles/solver/model/id",
            "before": "provider/model-v1",
            "after": "other/model-alias",
        }
    ]


def test_lock_diff_includes_non_provider_changes() -> None:
    old = _lock()
    new = _lock(timeout=1800)
    new["environment"] = "docker"
    new["digest"] = "digest-new"
    assert lock_diff(old, new) == [
        {"op": "replace", "path": "/environment", "before": "local", "after": "docker"},
        {
            "op": "replace",
            "path": "/job_overlay/agent_profiles/solver/model/timeout",
            "before": 300,
            "after": 1800,
        },
    ]


def test_lock_diff_records_add_remove_null_and_escaped_paths() -> None:
    old = {"a/b~c": None, "removed": [1], "digest": "old"}
    new = {"a/b~c": False, "added": None, "digest": "new"}
    assert lock_diff(old, new) == [
        {"op": "replace", "path": "/a~1b~0c", "before": None, "after": False},
        {"op": "add", "path": "/added", "after": None},
        {"op": "remove", "path": "/removed", "before": [1]},
    ]


def test_lock_diff_preserves_value_types_and_nested_digest() -> None:
    assert lock_diff(
        {"value": 1, "nested": {"digest": "a"}}, {"value": True, "nested": {"digest": "b"}}
    ) == [
        {"op": "replace", "path": "/nested/digest", "before": "a", "after": "b"},
        {"op": "replace", "path": "/value", "before": 1, "after": True},
    ]


def test_lock_diff_snapshots_changed_arrays_without_mutating_inputs() -> None:
    old = {"plugins": [{"id": "old"}]}
    new = {"plugins": [{"id": "new"}]}
    saved = deepcopy((old, new))
    changes = lock_diff(old, new)
    assert (old, new) == saved
    assert changes == [
        {"op": "replace", "path": "/plugins", "before": old["plugins"], "after": new["plugins"]}
    ]
    new["plugins"].append({"id": "another"})
    assert changes[0]["after"] == [{"id": "new"}]


def test_lock_diff_preserves_types_inside_arrays() -> None:
    assert lock_diff({"values": [1]}, {"values": [True]}) == [
        {"op": "replace", "path": "/values", "before": [1], "after": [True]}
    ]


def test_lock_diff_ignores_only_root_digest() -> None:
    assert lock_diff({"digest": "a"}, {"digest": "b"}) == []
    assert lock_diff(_lock(), _lock()) == []


@pytest.mark.parametrize("sealed", [False, True])
def test_resume_records_all_changes_for_sealed_and_unsealed(tmp_path: Path, sealed: bool) -> None:
    evidence = _attempt(tmp_path, sealed=sealed)
    original = (evidence.root / "lock.json").read_bytes()
    plan = _locate(tmp_path)
    assert plan.refused is None
    assert len(plan.activity.records) == 1
    new = _lock(id="new-model-alias", timeout=1800)
    new["digest"] = "digest-new"
    doc = _record_resume(evidence, plan.activity, plan, new)
    assert doc is not None
    assert doc["locked_config_digest"] == "digest-old"
    assert doc["resumed_under_digest"] == "digest-new"
    assert doc["lock_changed"] is True
    assert doc["lock_diff"] == lock_diff(_lock(), new)
    assert "lock_diff_error" not in doc
    assert plan.activity.records[-1].payload == doc
    assert plan.activity.records[-1].kind == "resume"
    assert (evidence.root / "lock.json").read_bytes() == original
    if sealed:
        assert doc["previous_status"] == "FAIL"
        assert doc["archived_result"] == "result.sealed-1.json"
        assert (evidence.root / "result.sealed-1.json").is_file()
    else:
        assert "archived_result" not in doc


def test_repeated_resume_keeps_original_diff_baseline(tmp_path: Path) -> None:
    evidence = _attempt(tmp_path)
    for model in ("alias-a", "alias-b"):
        plan = _locate(tmp_path)
        new = _lock(id=model)
        new["digest"] = f"digest-{model}"
        doc = _record_resume(evidence, plan.activity, plan, new)
        assert doc is not None
        assert doc["lock_diff"][0]["before"] == "provider/model-v1"
        assert doc["lock_diff"][0]["after"] == model
    activity = ActivityLog.open(evidence.root / "activity.jsonl")
    records = [record for record in activity.records if record.kind == "resume"]
    assert len(records) == 2
    assert records[0].request_id != records[1].request_id


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (None, "lock_summary_missing"),
        (b"{", "lock_summary_invalid"),
        (b"[]", "lock_summary_invalid"),
        (b"\xff", "lock_summary_invalid"),
    ],
)
def test_unavailable_original_lock_is_reported_not_refused(
    tmp_path: Path, raw: bytes | None, error: str
) -> None:
    evidence = _attempt(tmp_path)
    path = evidence.root / "lock.json"
    if raw is None:
        path.unlink()
    else:
        path.write_bytes(raw)
    plan = _locate(tmp_path)
    assert plan.refused is None
    doc = _record_resume(evidence, plan.activity, plan, {"digest": "digest-new"})
    assert doc is not None
    assert doc["lock_diff"] is None
    assert doc["lock_diff_error"] == error
    assert doc["lock_changed"] is True


def test_unreadable_original_lock_is_reported(tmp_path: Path) -> None:
    evidence = _attempt(tmp_path)
    path = evidence.root / "lock.json"
    path.unlink()
    path.mkdir()
    plan = _locate(tmp_path)
    doc = _record_resume(evidence, plan.activity, plan, {"digest": "digest-new"})
    assert doc is not None
    assert doc["lock_diff"] is None
    assert doc["lock_diff_error"] == "lock_summary_unreadable"


def test_resume_diff_redacts_values_before_return_and_activity_write(tmp_path: Path) -> None:
    evidence = _attempt(tmp_path)
    evidence.sentinels.append("private-credential-value")
    new = _lock(id="alias")
    new["options"] = {"credential": "private-credential-value", "extra": "sk-secretkey12345678"}
    plan = _locate(tmp_path)
    doc = _record_resume(evidence, plan.activity, plan, new)
    assert doc is not None
    serialized = json.dumps(doc) + (evidence.root / "activity.jsonl").read_text()
    assert "private-credential-value" not in serialized
    assert "sk-secretkey12345678" not in serialized
    assert "[REDACTED:secret]" in serialized


def test_task_identity_guard_remains_without_mutating_evidence(tmp_path: Path) -> None:
    evidence = _attempt(tmp_path, sealed=True)
    before = {path.name: path.read_bytes() for path in evidence.root.iterdir() if path.is_file()}
    plan = _locate(tmp_path, task="another-task")
    assert plan.refused is not None
    assert plan.refused[1].error is not None
    assert plan.refused[1].error["title"] == "activity_log_missing"
    assert {
        path.name: path.read_bytes() for path in evidence.root.iterdir() if path.is_file()
    } == before


def test_suite_auto_recovery_still_requires_matching_digest(tmp_path: Path) -> None:
    _attempt(tmp_path)
    plan = _locate_resume(
        tmp_path,
        lock_digest="digest-new",
        task_id="alpha",
        attempt_index=0,
        resume_attempt_id=None,
        suite_run_id="suite_test",
        recover_unsealed=True,
    )
    assert plan.refused is None
    assert plan.attempt_id is None
