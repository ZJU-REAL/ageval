"""Recorded terminal actions run again on a real local box."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from tests.helpers.box import local_box

from ageval.environments.protocol import WORKSPACE_PATH
from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.store import ACTIVITY_LOG_REL
from ageval.plugins.protocol import WinnerRef
from ageval.plugins.slots import EXECUTOR


class _Bash:
    @classmethod
    async def dispatch_terminal_action(cls, host, action, placement):
        arguments = action["arguments"]
        result = await host.exec(
            ["bash", "-lc", arguments["command"]],
            cwd=placement.workdir,
            timeout_sec=action.get("timeout_sec") or 30,
        )
        output = f"{result.stdout}{result.stderr}"
        return {
            "exit_code": int(result.exit_code),
            "output": output,
            "raw_output": output,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }


def _ctx(tmp_path: Path, actions: list[dict[str, object]]) -> SimpleNamespace:
    host = local_box(tmp_path / "box")
    asyncio.run(host.start())
    note = host.host_path(f"{WORKSPACE_PATH}/note.txt")
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("hello\n", encoding="utf-8")
    log = ActivityLog.open(tmp_path / "child" / ACTIVITY_LOG_REL)
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run",
            "trial_id": "trial",
            "attempt_id": "child",
            "task_id": "hello",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": "sha256:child",
            "environment_kind": "local",
            "environment_nonce": "n",
            "environment_handle": None,
        },
    )
    evidence = SimpleNamespace(
        root=tmp_path / "child",
        path=lambda rel: tmp_path / "child" / rel,
    )
    (tmp_path / "child").mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        host=host,
        activity=log,
        evidence=evidence,
        lock=SimpleNamespace(digest="sha256:child", resolved_references={}),
        bindings=SimpleNamespace(
            winners={EXECUTOR: WinnerRef(plugin_id="bash", impl=_Bash, priority=1, source="test")}
        ),
        replay_plan={
            "tool_semantics": "bash",
            "tool_semantics_version": "miniswe.bash/1",
            "identities": {"locked_config_digest": "sha256:source"},
            "actions": actions,
        },
        replay_source_id="source",
        replay_source_dir=tmp_path / "source",
        replay_provenance=None,
    )


def test_replay_display_rows_include_the_source_prompt_and_new_observation(tmp_path: Path) -> None:
    source = tmp_path / "dataset" / ".ageval" / "runs" / "source-attempt"
    source.mkdir(parents=True)
    (source / "trajectory.jsonl").write_text(
        json.dumps(
            {
                "type": "turn",
                "role": "user",
                "content": "Copy note.txt to out.txt, then submit.\n",
                "profile_id": "solver",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    child = tmp_path / "dataset" / ".ageval" / "runs" / "child"
    (child / "replay").mkdir(parents=True)
    (child / "replay" / "observations.jsonl").write_text(
        json.dumps(
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "exit_code": 0,
                "output": "",
                "raw_output": "",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ctx = SimpleNamespace(
        replay_plan={
            "actions": [
                {
                    "ordinal": 1,
                    "tool_call_id": "bash_1",
                    "executable": True,
                    "arguments": {"command": "cp note.txt out.txt"},
                }
            ]
        },
        replay_source_id="source-attempt",
        dataset_root=tmp_path / "dataset",
        evidence=SimpleNamespace(root=child),
        replay_provenance={"status": "matched", "parent_attempt_id": "source-attempt"},
    )
    from ageval.attempt.replay_exec import replay_display_rows

    rows = replay_display_rows(ctx)
    assert rows[0]["role"] == "user"
    assert "Copy note.txt" in str(rows[0]["content"])
    assert rows[1]["type"] == "tool_call"
    assert rows[1]["args"] == {"command": "cp note.txt out.txt"}
    assert rows[2]["type"] == "observation"
    assert rows[-1]["type"] == "terminal"
    assert rows[-1]["usage"] == {"unavailable": "not_reported"}


def test_replay_executes_and_ignores_recorded_stdout(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "cat note.txt", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "stale\n",
            }
        ],
    )
    from ageval.attempt.replay_exec import execute_recorded_actions

    outcome = asyncio.run(execute_recorded_actions(ctx))
    assert outcome["ok"] is True
    assert ctx.replay_provenance["status"] == "diverged"
    assert ctx.replay_provenance["first_divergence"]["field"] == "output"
    assert "hello" in (tmp_path / "child" / "replay" / "observations.jsonl").read_text(
        encoding="utf-8"
    )
    assert not any(record.kind == "model_turn" for record in ctx.activity.records)


def test_timing_text_is_not_a_divergence(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "printf 'done in 2s\\n'", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "done in 1.2s\n",
            }
        ],
    )
    from ageval.attempt.replay_exec import execute_recorded_actions

    asyncio.run(execute_recorded_actions(ctx))
    assert ctx.replay_provenance["status"] == "matched"
    assert "first_divergence" not in ctx.replay_provenance


def test_changed_declared_artifact_is_the_first_divergence(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "printf live > out.txt", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "",
            }
        ],
    )
    ctx.lock.resolved_references = {
        "artifacts": [{"id": "out", "path": "artifacts/out.txt", "kind": "file"}]
    }
    source = tmp_path / "source" / "task-artifacts"
    child = tmp_path / "child" / "task-artifacts"
    source.mkdir(parents=True)
    child.mkdir(parents=True)
    (source / "out.txt").write_text("recorded\n", encoding="utf-8")
    (child / "out.txt").write_text("live\n", encoding="utf-8")
    from ageval.attempt.replay_exec import execute_recorded_actions, note_artifact_divergence

    asyncio.run(execute_recorded_actions(ctx))
    assert ctx.replay_provenance["status"] == "matched"
    note_artifact_divergence(ctx)
    assert ctx.replay_provenance["status"] == "diverged"
    assert ctx.replay_provenance["first_divergence"]["field"] == "artifact"
    assert ctx.replay_provenance["first_divergence"]["artifact_id"] == "out"
    wrote = ctx.host.host_path(f"{WORKSPACE_PATH}/out.txt")
    assert wrote.read_text(encoding="utf-8") == "live"


def test_missing_child_artifact_is_a_divergence(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "true", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "",
            }
        ],
    )
    ctx.lock.resolved_references = {
        "artifacts": [{"id": "out", "path": "artifacts/out.txt", "kind": "file"}]
    }
    source = tmp_path / "source" / "task-artifacts"
    source.mkdir(parents=True)
    (source / "out.txt").write_text("recorded\n", encoding="utf-8")
    from ageval.attempt.replay_exec import execute_recorded_actions, note_artifact_divergence

    asyncio.run(execute_recorded_actions(ctx))
    note_artifact_divergence(ctx)
    assert ctx.replay_provenance["first_divergence"]["field"] == "artifact"


def test_reproduced_nonzero_exit_is_a_match(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "exit 1", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 1,
                "recorded_output": "",
            }
        ],
    )
    from ageval.attempt.replay_exec import execute_recorded_actions

    asyncio.run(execute_recorded_actions(ctx))
    assert ctx.replay_provenance["status"] == "matched"
    assert ctx.replay_provenance["reproduced_failure"] is True


def test_reproduced_failure_matches_and_stops_later_actions(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": "exit 1", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 1,
                "recorded_output": "",
            },
            {
                "ordinal": 2,
                "tool_call_id": "bash_2",
                "executable": True,
                "arguments": {"command": "printf later > note.txt", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "",
            },
        ],
    )
    # First action matches a failure, so the second still runs. Divergence stops the rest.
    ctx.replay_plan["actions"][0]["recorded_exit_code"] = 0
    from ageval.attempt.replay_exec import execute_recorded_actions

    asyncio.run(execute_recorded_actions(ctx))
    assert ctx.replay_provenance["status"] == "diverged"
    assert ctx.replay_provenance["actions_executed"] == 1
    note = ctx.host.host_path(f"{WORKSPACE_PATH}/note.txt")
    assert note.read_text(encoding="utf-8") == "hello\n"


def _mcp_retail_ctx(
    tmp_path: Path,
    actions: list[dict[str, object]],
    *,
    comparator: object = None,
) -> SimpleNamespace:
    import shutil
    import sys

    from ageval.runtime.mcp_proxy import McpRecordingProxy
    from ageval.runtime.mcp_runtime import McpRuntimeManager

    repo_root = Path(__file__).resolve().parents[2]
    task_data = (
        repo_root / "examples" / "datasets" / "minimal-demo" / "tasks" / "tau2-mcp-min" / "data"
    )
    host = local_box(tmp_path / "box")
    asyncio.run(host.start())
    ws = host.host_path(WORKSPACE_PATH)
    ws.mkdir(parents=True, exist_ok=True)
    for fname in ("initial_state.json", "retail_mcp_server.py"):
        shutil.copy2(task_data / fname, ws / fname)

    log = ActivityLog.open(tmp_path / "child" / ACTIVITY_LOG_REL)
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run",
            "trial_id": "trial",
            "attempt_id": "child",
            "task_id": "tau2-mcp-min",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": "sha256:child",
            "environment_kind": "local",
            "environment_nonce": "n",
            "environment_handle": None,
        },
    )
    mgr = McpRuntimeManager()
    asyncio.run(
        mgr.start(
            host,  # type: ignore[arg-type]
            server_specs=[
                {
                    "name": "retail",
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["retail_mcp_server.py"],
                    "version": "1.0.0",
                    "resettable": True,
                    "env": {"RETAIL_STATE_PATH": "artifacts/final-state.json"},
                }
            ],
        )
    )
    proxy = McpRecordingProxy(mgr, activity=log)
    mgr.proxy = proxy
    evidence = SimpleNamespace(
        root=tmp_path / "child",
        path=lambda rel: tmp_path / "child" / rel,
    )
    (tmp_path / "child").mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        host=host,
        activity=log,
        evidence=evidence,
        mcp_runtime=mgr,
        services=SimpleNamespace(get=lambda name: proxy if name == "mcp_proxy" else None),
        lock=SimpleNamespace(
            digest="sha256:child",
            resolved_references={
                "artifacts": [
                    {"id": "final-state", "path": "artifacts/final-state.json", "kind": "file"}
                ]
            },
        ),
        bindings=SimpleNamespace(winners={}),
        replay_plan={
            "tool_semantics": "mcp",
            "tool_semantics_version": "mcp.tools_call/1",
            "identities": {"locked_config_digest": "sha256:source"},
            "mcp_servers": [{"name": "retail", "version": "1.0.0", "resettable": True}],
            "actions": actions,
        },
        replay_source_id="source",
        replay_source_dir=tmp_path / "source",
        replay_comparator=comparator,
        replay_overrides=None,
        replay_provenance=None,
        dataset_root=tmp_path / "dataset",
    )


def test_mcp_replay_executes_real_server_without_double_logging(tmp_path: Path) -> None:
    from ageval.attempt.replay_exec import execute_recorded_actions, replay_display_rows

    ctx = _mcp_retail_ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "mcp_1",
                "tool_kind": "mcp",
                "server": "retail",
                "server_version": "1.0.0",
                "tool_name": "find_customer",
                "arguments": {"email": "alex@example.com"},
                "timeout_sec": 30.0,
                "recorded_is_error": False,
                "recorded_structured_content": {
                    "ok": True,
                    "customer_id": "c_42",
                    "customer": {
                        "name": "Alex Retail",
                        "email": "alex@example.com",
                        "order_ids": ["#W1001"],
                    },
                },
                "recorded_output": "",
                "executable": True,
                "missing": [],
            }
        ],
    )
    try:
        outcome = asyncio.run(execute_recorded_actions(ctx))
        asyncio.run(ctx.mcp_runtime.seal_run())
    finally:
        asyncio.run(ctx.mcp_runtime.stop())

    assert outcome == {"ok": True, "replay_status": "matched"}
    assert ctx.replay_provenance["status"] == "matched"
    assert ctx.replay_provenance["comparator"] == "mcp_semantic_json"
    assert ctx.replay_provenance["source_mcp_servers"] == {"retail": "1.0.0"}
    assert ctx.replay_provenance["target_mcp_servers"] == {"retail": "1.0.0"}
    tool_records = [r for r in ctx.activity.records if r.kind == "tool_call"]
    assert len(tool_records) == 2  # single in_flight + single completed (no double-logging)
    assert (ctx.host.host_path(f"{WORKSPACE_PATH}/artifacts/final-state.json")).is_file()

    rows = replay_display_rows(ctx)
    assert rows[0]["type"] == "tool_call"
    assert rows[0]["function_name"] == "retail.find_customer"
    assert rows[0]["source"] == "mcp"
    assert rows[1]["type"] == "observation"
    assert rows[-1]["type"] == "terminal"
    assert rows[-1]["usage"] == {"unavailable": "not_reported"}


def test_mcp_replay_stops_at_first_semantic_divergence_and_checks_state(tmp_path: Path) -> None:
    from ageval.attempt.replay_exec import execute_recorded_actions, note_artifact_divergence
    from ageval.evidence.replay_compare import SemanticComparatorConfig

    ctx = _mcp_retail_ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "mcp_1",
                "tool_kind": "mcp",
                "server": "retail",
                "server_version": "1.0.0",
                "tool_name": "find_customer",
                "arguments": {"email": "alex@example.com"},
                "timeout_sec": 30.0,
                "recorded_is_error": False,
                "recorded_structured_content": {
                    "ok": True,
                    "customer_id": "cust_WRONG",
                    "customer": {
                        "name": "Alex Retail",
                        "email": "alex@example.com",
                        "order_ids": ["#W1001"],
                    },
                },
                "recorded_output": "",
                "executable": True,
                "missing": [],
            },
            {
                "ordinal": 2,
                "tool_call_id": "mcp_2",
                "tool_kind": "mcp",
                "server": "retail",
                "server_version": "1.0.0",
                "tool_name": "get_order",
                "arguments": {"order_id": "ord_1001"},
                "timeout_sec": 30.0,
                "recorded_is_error": False,
                "recorded_structured_content": {"ok": True},
                "recorded_output": "",
                "executable": True,
                "missing": [],
            },
        ],
        comparator=SemanticComparatorConfig(ignore_fields=("trace_id",)),
    )
    try:
        outcome = asyncio.run(execute_recorded_actions(ctx))
        asyncio.run(ctx.mcp_runtime.seal_run())
    finally:
        asyncio.run(ctx.mcp_runtime.stop())

    assert outcome == {"ok": True, "replay_status": "diverged"}
    assert ctx.replay_provenance["actions_executed"] == 1
    div = ctx.replay_provenance["first_divergence"]
    assert div["ordinal"] == 1
    assert div["tool_call_id"] == "mcp_1"
    assert div["server"] == "retail"
    assert div["tool_name"] == "find_customer"
    assert div["field"] == "semantic_output"
    assert div["path"] == "$.customer_id"

    # Also verify semantic artifact divergence with volatile ignore_fields
    ctx.replay_provenance["status"] = "matched"
    ctx.replay_provenance.pop("first_divergence", None)
    src_art = tmp_path / "source" / "task-artifacts"
    child_art = tmp_path / "child" / "task-artifacts"
    src_art.mkdir(parents=True)
    child_art.mkdir(parents=True)
    (src_art / "final-state.json").write_text(
        json.dumps({"order_id": "ord_1001", "trace_id": "a", "exchange_completed": True}),
        encoding="utf-8",
    )
    (child_art / "final-state.json").write_text(
        json.dumps({"order_id": "ord_1001", "trace_id": "b", "exchange_completed": False}),
        encoding="utf-8",
    )
    note_artifact_divergence(ctx)
    assert ctx.replay_provenance["status"] == "diverged"
    assert ctx.replay_provenance["first_divergence"]["field"] == "semantic_artifact"
    assert ctx.replay_provenance["first_divergence"]["path"] == "$.exchange_completed"
    assert "state_diff_summary" in ctx.replay_provenance


def test_replay_redacts_extra_sentinels_and_skips_unexecuted_bash_rows(tmp_path: Path) -> None:
    from ageval.attempt.replay_exec import execute_recorded_actions, replay_display_rows

    secret = "REPLAY_EXTRA_SENTINEL_42"
    ctx = _ctx(
        tmp_path,
        [
            {
                "ordinal": 1,
                "tool_call_id": "bash_1",
                "executable": True,
                "arguments": {"command": f"printf 'leak={secret}\\n'", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "different\n",
            },
            {
                "ordinal": 2,
                "tool_call_id": "bash_2",
                "executable": True,
                "arguments": {"command": "echo never-ran", "cwd": None},
                "timeout_sec": 30,
                "recorded_exit_code": 0,
                "recorded_output": "never-ran\n",
            },
        ],
    )
    ctx.evidence.sentinels = [secret]

    outcome = asyncio.run(execute_recorded_actions(ctx))
    assert outcome == {"ok": True, "replay_status": "diverged"}
    assert ctx.replay_provenance["actions_executed"] == 1

    obs_text = (tmp_path / "child" / "replay" / "observations.jsonl").read_text(encoding="utf-8")
    assert secret not in obs_text
    assert "[REDACTED:secret]" in obs_text

    rows = replay_display_rows(ctx)
    call_ids = [row["tool_call_id"] for row in rows if row.get("type") == "tool_call"]
    obs_ids = [row["tool_call_id"] for row in rows if row.get("type") == "observation"]
    assert call_ids == ["bash_1"]
    assert obs_ids == ["bash_1"]
