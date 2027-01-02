"""Replay input manifest: completeness, redaction, and identity preflight."""

from __future__ import annotations

import json
from pathlib import Path

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.checkpoints import prune_recovery_bundle
from ageval.evidence.replay_input import (
    build_replay_input,
    compare_identities,
    diagnose_replay,
    normalize_output,
    write_replay_input,
)
from ageval.evidence.store import ACTIVITY_LOG_REL, REPLAY_INPUT_REL
from ageval.plugins.base import BaseExecutor


def _log(path: Path) -> ActivityLog:
    log = ActivityLog.open(path)
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run_1",
            "trial_id": "trial_1",
            "attempt_id": path.parent.name,
            "task_id": "hello",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": "sha256:abc",
            "environment_kind": "local",
            "environment_nonce": "n",
            "environment_handle": None,
        },
    )
    return log


def _bash(
    log: ActivityLog, call_id: str, command: str, *, exit_code: int = 0, output: str = "ok"
) -> None:
    log.append(
        request_id=f"tool_{call_id}",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": call_id,
            "tool_name": "bash",
            "tool_kind": "execute",
            "arguments": {"command": command},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": 30.0,
            "deadline_utc": None,
        },
    )
    log.append(
        request_id=f"tool_{call_id}",
        kind="tool_call",
        status="completed",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": call_id,
            "outcome": "ok" if exit_code == 0 else "error",
            "exit_code": exit_code,
            "content": output,
            "stderr": None,
            "raw_output": None,
            "checkpoint_seq": None,
        },
    )


def _ids(**overrides: str) -> dict[str, str]:
    base = {
        "task_id": "hello",
        "dataset_id": "demo",
        "dataset_version": "1",
        "environment": "local",
        "locked_config_digest": "sha256:abc",
        "eval_digest": "sha256:eval",
        "image": "",
    }
    base.update(overrides)
    return base


def _bash_classifier(pairs):
    actions = []
    missing = []
    for index, pair in enumerate(pairs, start=1):
        command = ""
        arguments = pair.get("arguments")
        if isinstance(arguments, dict):
            command = str(arguments.get("command") or "")
        row_missing = []
        if "[REDACTED" in command:
            row_missing.append("command_redacted")
        if pair.get("tool_name") != "bash":
            row_missing.append("unsupported_action")
        actions.append(
            {
                "ordinal": index,
                "tool_call_id": pair.get("tool_call_id"),
                "tool_name": pair.get("tool_name"),
                "arguments": {"command": command, "cwd": None},
                "timeout_sec": pair.get("timeout_sec"),
                "recorded_exit_code": pair.get("recorded_exit_code"),
                "recorded_output": pair.get("recorded_output"),
                "executable": not row_missing,
                "missing": row_missing,
            }
        )
        missing.extend(row_missing)
    return {
        "tool_semantics": "bash",
        "tool_semantics_version": "miniswe.bash/1",
        "actions": actions,
        "missing": missing,
    }


def test_bash_program_is_replayable(tmp_path: Path) -> None:
    log = _log(tmp_path / "att" / ACTIVITY_LOG_REL)
    _bash(log, "bash_1", "echo hi", output="hi\n")
    document = build_replay_input(log.records, _ids(), _bash_classifier)
    assert document["replayable"] is True
    actions = document["actions"]
    assert isinstance(actions, list)
    assert actions[0]["arguments"] == {"command": "echo hi", "cwd": None}
    assert actions[0]["executable"] is True


def test_redacted_command_is_not_replayable(tmp_path: Path) -> None:
    log = _log(tmp_path / "att" / ACTIVITY_LOG_REL)
    _bash(log, "bash_1", "echo [REDACTED:secret]")
    document = build_replay_input(log.records, _ids(), _bash_classifier)
    assert document["replayable"] is False
    missing = document["missing"]
    assert isinstance(missing, list)
    assert "command_redacted" in missing


def test_unsupported_action_is_not_skipped(tmp_path: Path) -> None:
    log = _log(tmp_path / "att" / ACTIVITY_LOG_REL)
    log.append(
        request_id="tool_browser",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "browser_1",
            "tool_name": "browser",
            "tool_kind": "domain",
            "arguments": {"url": "https://example.test"},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": None,
            "deadline_utc": None,
        },
    )
    log.append(
        request_id="tool_browser",
        kind="tool_call",
        status="completed",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "browser_1",
            "outcome": "ok",
            "exit_code": 0,
            "content": "",
            "stderr": None,
            "raw_output": None,
            "checkpoint_seq": None,
        },
    )
    document = build_replay_input(log.records, _ids(), _bash_classifier)
    assert document["replayable"] is False
    missing = document["missing"]
    assert isinstance(missing, list)
    assert "unsupported_action" in missing


def test_executor_without_adapter_states_the_gap(tmp_path: Path) -> None:
    log = _log(tmp_path / "att" / ACTIVITY_LOG_REL)
    _bash(log, "bash_1", "echo hi")
    document = build_replay_input(log.records, _ids(), BaseExecutor.classify_replay_actions)
    assert document["replayable"] is False
    assert document["missing"] == ["terminal_replay_unsupported"]


def test_missing_bundle_is_diagnosed_before_effects(tmp_path: Path) -> None:
    diagnosis = diagnose_replay(tmp_path / "missing", _ids(), _bash_classifier)
    assert diagnosis.replayable is False
    assert diagnosis.error == "recovery_state_missing"


def test_image_mismatch_blocks_replay(tmp_path: Path) -> None:
    attempt = tmp_path / "att"
    log = _log(attempt / ACTIVITY_LOG_REL)
    _bash(log, "bash_1", "echo hi")
    (attempt / "lock.json").write_text(
        json.dumps(
            {
                "task_id": "hello",
                "dataset_id": "demo",
                "environment": "docker",
                "eval_digest": "sha256:eval",
            }
        ),
        encoding="utf-8",
    )
    write_replay_input(
        attempt,
        build_replay_input(
            log.records,
            _ids(environment="docker", image="ghcr.io/example/attempt:1"),
            _bash_classifier,
        ),
    )
    diagnosis = diagnose_replay(
        attempt,
        _ids(environment="docker", image="ghcr.io/example/attempt:2"),
        _bash_classifier,
    )
    assert diagnosis.replayable is False
    assert "image" in diagnosis.mismatches


def test_timing_text_is_not_a_normalized_difference() -> None:
    assert normalize_output("done in 1.2s pid=9") == normalize_output("done in 40s PID: 100")
    assert normalize_output("hello") != normalize_output("goodbye")


def test_prune_removes_replay_input_with_the_bundle(tmp_path: Path) -> None:
    (tmp_path / ACTIVITY_LOG_REL).write_text("", encoding="utf-8")
    (tmp_path / REPLAY_INPUT_REL).write_text("{}\n", encoding="utf-8")
    prune_recovery_bundle(tmp_path)
    assert not (tmp_path / REPLAY_INPUT_REL).is_file()
    assert not (tmp_path / ACTIVITY_LOG_REL).is_file()


def test_identity_compare_ignores_unrecorded_eval_digest() -> None:
    assert compare_identities(_ids(eval_digest=""), _ids(eval_digest="sha256:now")) == ()
    assert compare_identities(_ids(), _ids(task_id="other")) == ("task_id",)


def _mcp_call(
    log: ActivityLog,
    call_id: str,
    *,
    server: str = "retail",
    tool_name: str = "find_customer",
    arguments: object = None,
    structured: object = None,
    is_error: bool = False,
    complete: bool = True,
    server_version: str = "1.0.0",
) -> None:
    payload: dict[str, object] = {
        "session_id": "s",
        "invoke_request_id": "req",
        "tool_call_id": call_id,
        "tool_name": tool_name,
        "tool_kind": "mcp",
        "server": server,
        "server_version": server_version,
        "arguments": arguments,
        "replay_safe": False,
        "system_effect": False,
        "timeout_sec": 30.0,
        "deadline_utc": None,
        "call_index": 1,
    }
    log.append(
        request_id=f"mcp_s_{call_id}",
        kind="tool_call",
        status="in_flight",
        payload=payload,
    )
    if complete:
        done: dict[str, object] = {
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": call_id,
            "tool_kind": "mcp",
            "server": server,
            "server_version": server_version,
            "tool_name": tool_name,
            "outcome": "error" if is_error else "ok",
            "is_error": is_error,
            "exit_code": None,
            "content": json.dumps(structured) if structured is not None else "",
            "stderr": None,
            "raw_output": {
                "isError": is_error,
                "structuredContent": structured,
            },
            "checkpoint_seq": None,
            "call_index": 1,
        }
        if structured is not None:
            done["structured_content"] = structured
        log.append(
            request_id=f"mcp_s_{call_id}",
            kind="tool_call",
            status="completed",
            payload=done,
        )


def test_mcp_program_is_replayable_independent_of_executor(tmp_path: Path) -> None:
    log = _log(tmp_path / "att" / ACTIVITY_LOG_REL)
    _mcp_call(
        log,
        "mcp_1",
        arguments={"email": "a@example.test"},
        structured={"ok": True, "customer_id": "c1"},
    )
    servers = [
        {
            "name": "retail",
            "transport": "stdio",
            "command": "python3",
            "args": ["retail_mcp_server.py"],
            "version": "1.0.0",
            "resettable": True,
        }
    ]
    document = build_replay_input(
        log.records,
        _ids(),
        BaseExecutor.classify_replay_actions,
        mcp_servers=servers,
    )
    assert document["replayable"] is True
    assert document["tool_semantics"] == "mcp"
    assert document["tool_semantics_version"] == "mcp.tools_call/1"
    actions = document["actions"]
    assert isinstance(actions, list) and len(actions) == 1
    assert actions[0]["server"] == "retail"
    assert actions[0]["server_version"] == "1.0.0"
    assert actions[0]["recorded_structured_content"] == {"ok": True, "customer_id": "c1"}


def test_mcp_preflight_refusals(tmp_path: Path) -> None:
    # 1. record_observation-only legacy trace
    obs_log = _log(tmp_path / "obs" / ACTIVITY_LOG_REL)
    obs_log.append(
        request_id="obs_s_tc1",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "tc1",
            "tool_name": "lookup",
            "tool_kind": "domain",
            "arguments": {},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": None,
            "deadline_utc": None,
        },
    )
    obs_log.append(
        request_id="obs_s_tc1",
        kind="tool_call",
        status="completed",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "tc1",
            "outcome": "ok",
            "exit_code": None,
            "content": "ok",
            "stderr": None,
            "raw_output": None,
            "checkpoint_seq": None,
        },
    )
    obs_doc = build_replay_input(obs_log.records, _ids(), BaseExecutor.classify_replay_actions)
    assert obs_doc["replayable"] is False
    obs_missing = obs_doc["missing"]
    assert isinstance(obs_missing, list)
    assert "record_observation_only" in obs_missing

    # 2. Missing arguments & nested redacted arguments
    bad_log = _log(tmp_path / "bad" / ACTIVITY_LOG_REL)
    _mcp_call(bad_log, "mcp_missing", arguments=None, structured={"ok": True})
    _mcp_call(
        bad_log,
        "mcp_redacted",
        arguments={"nested": [{"token": "Bearer [REDACTED:secret]"}]},
        structured={"ok": True},
    )
    bad_doc = build_replay_input(bad_log.records, _ids(), BaseExecutor.classify_replay_actions)
    assert bad_doc["replayable"] is False
    bad_missing = bad_doc["missing"]
    assert isinstance(bad_missing, list)
    assert "arguments_missing" in bad_missing
    assert "arguments_redacted" in bad_missing

    # 3. Concurrent unserializable MCP calls
    conc_log = _log(tmp_path / "conc" / ACTIVITY_LOG_REL)
    _mcp_call(conc_log, "mcp_a", arguments={"a": 1}, complete=False)
    _mcp_call(conc_log, "mcp_b", arguments={"b": 2}, structured={"ok": True})
    conc_doc = build_replay_input(conc_log.records, _ids(), BaseExecutor.classify_replay_actions)
    assert conc_doc["replayable"] is False
    conc_missing = conc_doc["missing"]
    assert isinstance(conc_missing, list)
    assert "concurrent_actions" in conc_missing
    assert "action_incomplete" in conc_missing

    # 4. Non-resettable server, unknown server, unknown override target
    attempt = tmp_path / "nonreset"
    nr_log = _log(attempt / ACTIVITY_LOG_REL)
    _mcp_call(nr_log, "mcp_1", server="remote_ext", arguments={"q": "x"}, structured={"ok": True})
    (attempt / "lock.json").write_text(
        json.dumps(
            {
                "task_id": "hello",
                "dataset_id": "demo",
                "environment": "local",
                "eval_digest": "sha256:eval",
                "mcp_servers": [
                    {
                        "name": "remote_ext",
                        "transport": "http",
                        "url": "https://mcp.example.test/rpc",
                        "resettable": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    diag_nr = diagnose_replay(
        attempt,
        _ids(),
        BaseExecutor.classify_replay_actions,
        current_mcp_servers=[
            {
                "name": "remote_ext",
                "transport": "http",
                "url": "https://mcp.example.test/rpc",
                "resettable": False,
            }
        ],
    )
    assert diag_nr.replayable is False
    assert "mcp_server_not_resettable" in diag_nr.missing

    diag_unk = diagnose_replay(
        attempt,
        _ids(),
        BaseExecutor.classify_replay_actions,
        current_mcp_servers=[],
        override_server_names=("nonexistent",),
    )
    assert diag_unk.replayable is False
    assert "unknown_mcp_server" in diag_unk.missing
    assert "unknown_mcp_override_target" in diag_unk.missing


def test_mcp_identity_diff_relaxation_and_strictness(tmp_path: Path) -> None:
    attempt = tmp_path / "mcp_diff"
    log = _log(attempt / ACTIVITY_LOG_REL)
    _mcp_call(log, "mcp_1", arguments={"email": "a@example.test"}, structured={"ok": True})
    src_servers = [
        {
            "name": "retail",
            "transport": "stdio",
            "command": "python3",
            "args": ["retail_v1.py"],
            "version": "1.0.0",
            "resettable": True,
        }
    ]
    cur_servers = [
        {
            "name": "retail",
            "transport": "stdio",
            "command": "python3",
            "args": ["retail_v2.py"],
            "version": "2.0.0",
            "resettable": True,
        }
    ]
    (attempt / "lock.json").write_text(
        json.dumps(
            {
                "task_id": "hello",
                "dataset_id": "demo",
                "environment": "local",
                "eval_digest": "sha256:eval",
                "mcp_servers": src_servers,
            }
        ),
        encoding="utf-8",
    )
    # Without override flags, mcp_servers drift and environment drift both refuse
    strict = diagnose_replay(
        attempt,
        _ids(environment="docker"),
        BaseExecutor.classify_replay_actions,
        current_mcp_servers=cur_servers,
    )
    assert strict.replayable is False
    assert "environment" in strict.mismatches
    assert "mcp_servers" in strict.mismatches

    # With allow_profile_diff and allow_mcp_diff, those are allowed, but eval_digest stays fixed
    relaxed = diagnose_replay(
        attempt,
        _ids(environment="docker"),
        BaseExecutor.classify_replay_actions,
        current_mcp_servers=cur_servers,
        allow_profile_diff=True,
        allow_mcp_diff=True,
    )
    assert relaxed.replayable is True

    eval_drift = diagnose_replay(
        attempt,
        _ids(environment="docker", eval_digest="sha256:changed"),
        BaseExecutor.classify_replay_actions,
        current_mcp_servers=cur_servers,
        allow_profile_diff=True,
        allow_mcp_diff=True,
    )
    assert eval_drift.replayable is False
    assert "eval_digest" in eval_drift.mismatches


def test_semantic_comparator_bool_int_wildcards_and_non_masking() -> None:
    from ageval.evidence.replay_compare import (
        SemanticComparatorConfig,
        first_semantic_diff,
        mcp_action_divergence,
        semantic_artifact_divergence,
    )

    # Key order ignored; bool != int; list order sensitive
    assert first_semantic_diff({"b": 2, "a": 1}, {"a": 1, "b": 2}) is None
    diff_bool = first_semantic_diff({"ok": True}, {"ok": 1})
    assert diff_bool is not None and diff_bool.path == "$.ok"
    diff_order = first_semantic_diff({"items": ["a", "b"]}, {"items": ["b", "a"]})
    assert diff_order is not None and diff_order.path == "$.items[0]"

    # Volatile fields ignored without masking real state mutations
    cfg = SemanticComparatorConfig(
        ignore_fields=("timestamp", "items[*].trace_id", "artifact:final-state:meta.generated_at")
    )
    planned = {
        "ordinal": 2,
        "tool_call_id": "mcp_2",
        "server": "retail",
        "tool_name": "get_order",
        "recorded_is_error": False,
        "recorded_structured_content": {
            "ok": True,
            "timestamp": "2026-01-01T00:00:00Z",
            "items": [{"id": "i1", "trace_id": "t1"}],
        },
        "recorded_output": "",
    }
    assert (
        mcp_action_divergence(
            planned,
            observed_is_error=False,
            observed_structured={
                "ok": True,
                "timestamp": "2026-12-12T12:00:00Z",
                "items": [{"id": "i1", "trace_id": "t999"}],
            },
            observed_text="",
            config=cfg,
        )
        is None
    )
    real_bug = mcp_action_divergence(
        planned,
        observed_is_error=False,
        observed_structured={
            "ok": True,
            "timestamp": "2026-12-12T12:00:00Z",
            "items": [{"id": "i2", "trace_id": "t999"}],
        },
        observed_text="",
        config=cfg,
    )
    assert real_bug is not None
    assert real_bug["field"] == "semantic_output"
    assert real_bug["ordinal"] == 2
    assert real_bug["server"] == "retail"
    assert real_bug["tool_name"] == "get_order"
    assert real_bug["path"] == "$.items[0].id"

    # Artifact semantic comparison honors artifact-scoped ignore_fields without masking state bug
    src_state = json.dumps(
        {"order_id": "O1", "status": "exchange_requested", "meta": {"generated_at": "t1"}}
    ).encode("utf-8")
    ok_child = json.dumps(
        {"order_id": "O1", "status": "exchange_requested", "meta": {"generated_at": "t2"}}
    ).encode("utf-8")
    bug_child = json.dumps(
        {"order_id": "O1", "status": "cancelled", "meta": {"generated_at": "t2"}}
    ).encode("utf-8")
    assert semantic_artifact_divergence("final-state", src_state, ok_child, config=cfg) is None
    art_diff = semantic_artifact_divergence("final-state", src_state, bug_child, config=cfg)
    assert art_diff is not None
    assert art_diff["field"] == "semantic_artifact"
    assert art_diff["artifact_id"] == "final-state"
    assert art_diff["path"] == "$.status"


def test_aborted_tool_call_clears_open_ids_without_concurrent_actions(tmp_path: Path) -> None:
    from ageval.evidence.replay_input import pair_tool_calls

    log = _log(tmp_path / "aborted" / ACTIVITY_LOG_REL)
    log.append(
        request_id="tool_call_1",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "call_1",
            "tool_name": "bash",
            "tool_kind": "execute",
            "arguments": {"command": "echo first"},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": 30.0,
            "deadline_utc": None,
        },
    )
    log.append(
        request_id="tool_call_1",
        kind="tool_call",
        status="aborted",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "call_1",
            "reason": "preempted",
        },
    )
    _bash(log, "call_2", "echo second", output="second\n")

    pairs, missing = pair_tool_calls(log.records)
    assert "concurrent_actions" not in missing
    assert [pair["tool_call_id"] for pair in pairs] == ["call_1", "call_2"]
    assert pairs[0]["completed"] is False
    assert pairs[1]["completed"] is True

    # Retrying an aborted tool call with the same ID completes cleanly without concurrency flags.
    retry_log = _log(tmp_path / "retried" / ACTIVITY_LOG_REL)
    retry_log.append(
        request_id="tool_call_1",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "call_1",
            "tool_name": "bash",
            "tool_kind": "execute",
            "arguments": {"command": "echo first"},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": 30.0,
            "deadline_utc": None,
        },
    )
    retry_log.append(
        request_id="tool_call_1",
        kind="tool_call",
        status="aborted",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "call_1",
            "reason": "preempted",
        },
    )
    _bash(retry_log, "call_1", "echo first", output="first\n")
    retried_pairs, retried_missing = pair_tool_calls(retry_log.records)
    assert retried_missing == ()
    assert len(retried_pairs) == 1
    assert retried_pairs[0]["completed"] is True
