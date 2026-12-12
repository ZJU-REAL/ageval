"""Public replay on environment local: real exec, no solver call, source untouched."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ageval.cli.main import app

ROOT = Path(__file__).resolve().parents[2]

_DATASET = """\
format: ageval.dataset/1
dataset_id: test/replay-local
version: "0.1.0"
description: Terminal action replay on a local box.
tasks:
  root: tasks
"""

_PROFILES = """\
format: ageval.profiles/1
environment: local
agent_profiles:
  solver:
    executor: miniswe
    model:
      id: openai/replay
      api: chat
    api_key: ${SOLVER_API_KEY}
    base_url: http://127.0.0.1:9/v1
    extensions:
      - plugin: miniswe
      - plugin: local
"""

_TASK = """\
format: ageval.task/1
task_id: hello
parameters:
  seed: 1
agent_profiles:
  - id: solver
limits:
  wall_time_seconds: 60
  environment_seconds: 30
  evaluate_seconds: 30
  agent_invocations: 1
"""

_EVAL = """\
def evaluate(inputs):
    del inputs
    return {"status": "FAIL", "score": 0.0, "metrics": {}}
"""

_RUN = """\
from ageval_sdk import RunContext, RunTerminal

async def run(ctx: RunContext) -> RunTerminal:
    del ctx
    return RunTerminal.completed("unused")
"""


def _install(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    from ageval.plugins import bootstrap as boot
    from ageval.plugins.registry import reset_global_registry
    from ageval.plugins.store import install_from_path

    home.mkdir()
    monkeypatch.setenv("AGEVAL_HOME", str(home))
    monkeypatch.setenv("SOLVER_API_KEY", "ci-solver-locator")
    boot._BOOTSTRAPPED = False  # type: ignore[attr-defined]
    reset_global_registry()
    install_from_path(ROOT / "plugins" / "miniswe")


def _dataset(root: Path, seed: str) -> None:
    (root / "tasks" / "hello" / "data").mkdir(parents=True)
    (root / "tasks" / "hello" / "evaluation").mkdir()
    (root / "ageval.yaml").write_text(_DATASET, encoding="utf-8")
    (root / "profiles.yaml").write_text(_PROFILES, encoding="utf-8")
    (root / "tasks" / "hello" / "task.yaml").write_text(_TASK, encoding="utf-8")
    (root / "tasks" / "hello" / "run.py").write_text(_RUN, encoding="utf-8")
    (root / "tasks" / "hello" / "evaluator.py").write_text(_EVAL, encoding="utf-8")
    (root / "tasks" / "hello" / "evaluation" / "gold.txt").write_text(
        "secret-gold\n", encoding="utf-8"
    )
    (root / "tasks" / "hello" / "data" / "note.txt").write_text(seed, encoding="utf-8")


def _activity(attempt: Path, command: str, output: str, exit_code: int) -> None:
    from ageval.evidence.activity_log import ActivityLog
    from ageval.evidence.store import ACTIVITY_LOG_REL

    log = ActivityLog.open(attempt / ACTIVITY_LOG_REL)
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run",
            "trial_id": "trial",
            "attempt_id": attempt.name,
            "task_id": "hello",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": "sha256:source",
            "environment_kind": "local",
            "environment_nonce": "n",
            "environment_handle": None,
        },
    )
    log.append(
        request_id="tool_bash_1",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "bash_1",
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
        request_id="tool_bash_1",
        kind="tool_call",
        status="completed",
        payload={
            "session_id": "s",
            "invoke_request_id": "req",
            "tool_call_id": "bash_1",
            "outcome": "ok" if exit_code == 0 else "error",
            "exit_code": exit_code,
            "content": output,
            "stderr": None,
            "raw_output": None,
            "checkpoint_seq": None,
        },
    )


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cli_replays_bash_without_a_model_or_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, tmp_path / "home")
    dataset = tmp_path / "dataset"
    _dataset(dataset, "hello\n")
    locked = CliRunner().invoke(
        app,
        ["lock", str(dataset), "--task", "hello", "--profiles", str(dataset / "profiles.yaml")],
    )
    assert locked.exit_code == 0, locked.stderr
    source = dataset / ".ageval" / "runs" / "source-attempt"
    source.mkdir(parents=True)
    (source / "lock.json").write_text(locked.stdout, encoding="utf-8")
    _activity(source, "cat note.txt", "hello\n", 0)
    before = _digest(source / "activity.jsonl")
    result = CliRunner().invoke(
        app,
        ["replay", str(dataset), "--run", "source-attempt", "--keep-recovery-state", "--json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "matched"
    assert report["source_attempt_id"] == "source-attempt"
    assert report["attempt_id"] not in {"", "source-attempt"}
    assert report["evaluator_status"] is None
    assert _digest(source / "activity.jsonl") == before
    child = dataset / ".ageval" / "runs" / report["attempt_id"]
    sealed = json.loads((child / "result.json").read_text(encoding="utf-8"))
    assert sealed["status"] != "PASS"
    assert sealed["error"]["title"] == "not_evaluated"
    assert sealed["replay"]["status"] == "matched"
    assert sealed["agent_invocations"] == 0
    activity = (child / "activity.jsonl").read_text(encoding="utf-8")
    assert "model_turn" not in activity
    assert "hello" in (child / "replay" / "observations.jsonl").read_text(encoding="utf-8")
    assert "secret-gold" not in activity


def test_evaluate_grades_new_artifacts_and_replay_match_is_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, tmp_path / "home")
    dataset = tmp_path / "dataset"
    _dataset(dataset, "hello\n")
    locked = CliRunner().invoke(
        app,
        ["lock", str(dataset), "--task", "hello", "--profiles", str(dataset / "profiles.yaml")],
    )
    assert locked.exit_code == 0, locked.stderr
    source = dataset / ".ageval" / "runs" / "source-attempt"
    source.mkdir(parents=True)
    (source / "lock.json").write_text(locked.stdout, encoding="utf-8")
    _activity(source, "cat note.txt", "hello\n", 0)
    result = CliRunner().invoke(
        app,
        ["replay", str(dataset), "--run", "source-attempt", "--evaluate", "--json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "matched"
    assert report["evaluator_status"] == "FAIL"
    child = dataset / ".ageval" / "runs" / report["attempt_id"]
    sealed = json.loads((child / "result.json").read_text(encoding="utf-8"))
    assert sealed["status"] == "FAIL"
    assert sealed["replay"]["evaluated"] is True


def _copy_tau2_dataset(root: Path) -> None:
    import shutil

    src_task = ROOT / "examples" / "datasets" / "minimal-demo" / "tasks" / "tau2-mcp-min"
    shutil.copytree(src_task, root / "tasks" / "tau2-mcp-min")
    (root / "ageval.yaml").write_text(
        """\
format: ageval.dataset/1
dataset_id: test/mcp-replay
version: "0.1.0"
description: MCP replay test dataset.
tasks:
  root: tasks
""",
        encoding="utf-8",
    )
    (root / "profiles.yaml").write_text(
        """\
format: ageval.profiles/1
environment: local
agent_profiles:
  "*":
    executor: openai-http
    model:
      id: openai/replay-test
      api: chat
    api_key: ${SOLVER_API_KEY}
    base_url: http://127.0.0.1:9/v1
""",
        encoding="utf-8",
    )


def _record_tau2_source_attempt(dataset: Path, attempt_id: str) -> Path:
    import asyncio
    import shutil
    import sys

    from tests.helpers.box import local_box

    from ageval.environments.protocol import WORKSPACE_PATH
    from ageval.evidence.activity_log import ActivityLog
    from ageval.evidence.store import ACTIVITY_LOG_REL, TASK_ARTIFACTS_REL
    from ageval.runtime.mcp_proxy import McpRecordingProxy
    from ageval.runtime.mcp_runtime import McpRuntimeManager

    locked = CliRunner().invoke(
        app,
        [
            "lock",
            str(dataset),
            "--task",
            "tau2-mcp-min",
            "--profiles",
            str(dataset / "profiles.yaml"),
        ],
    )
    assert locked.exit_code == 0, locked.stderr
    source = dataset / ".ageval" / "runs" / attempt_id
    source.mkdir(parents=True)
    (source / "lock.json").write_text(locked.stdout, encoding="utf-8")
    lock_doc = json.loads(locked.stdout)

    log = ActivityLog.open(source / ACTIVITY_LOG_REL)
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run_src",
            "trial_id": "trial_src",
            "attempt_id": attempt_id,
            "task_id": "tau2-mcp-min",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": str(lock_doc["digest"]),
            "environment_kind": "local",
            "environment_nonce": "n",
            "environment_handle": None,
        },
    )
    # Record a real execution of the 5 retail MCP calls via the real McpRecordingProxy.
    box = local_box(dataset / ".tmp-seed-box")
    asyncio.run(box.start())
    ws = box.host_path(WORKSPACE_PATH)
    shutil.copytree(dataset / "tasks" / "tau2-mcp-min" / "data", ws, dirs_exist_ok=True)
    mgr = McpRuntimeManager()
    specs = [
        {**dict(row), "command": sys.executable}
        for row in lock_doc.get("mcp_servers", [])
        if isinstance(row, dict)
    ]
    asyncio.run(mgr.start(box, server_specs=specs))  # type: ignore[arg-type]
    proxy = McpRecordingProxy(mgr, activity=log)
    try:
        proxy.call_tool("retail", "find_customer", {"email": "alex@example.com"})
        proxy.call_tool("retail", "get_order", {"order_id": "#W1001"})
        proxy.call_tool("retail", "get_product", {"item_id": "item_headphones"})
        proxy.call_tool(
            "retail",
            "request_exchange",
            {
                "order_id": "#W1001",
                "from_item_ids": ["item_headphones"],
                "to_item_ids": ["item_headphones_black"],
            },
        )
        proxy.call_tool("retail", "done", {"note": "exchange complete"})
        asyncio.run(mgr.seal_run())
    finally:
        asyncio.run(mgr.stop())
    art_dir = source / TASK_ARTIFACTS_REL
    art_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ws / "artifacts" / "final-state.json", art_dir / "final-state.json")
    asyncio.run(box.stop(delete=True))
    return source


def test_cli_mcp_replay_reproduces_and_catches_override_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setenv("SOLVER_API_KEY", "ci-solver-locator")
    dataset = tmp_path / "dataset"
    _copy_tau2_dataset(dataset)
    source = _record_tau2_source_attempt(dataset, "src-mcp-1")
    before = _digest(source / "activity.jsonl")

    # 1. Exact reproduction without solver inference + --evaluate => PASS from evaluator.py
    exact = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--evaluate",
            "--keep-recovery-state",
            "--json",
        ],
    )
    assert exact.exit_code == 0, exact.stdout + exact.stderr
    exact_report = json.loads(exact.stdout)
    assert exact_report["status"] == "matched"
    assert exact_report["evaluator_status"] == "PASS"
    assert exact_report["comparator"] == "mcp_semantic_json"
    assert exact_report["source_mcp_servers"] == {"retail": "1.0.0"}
    assert exact_report["target_mcp_servers"] == {"retail": "1.0.0"}
    assert _digest(source / "activity.jsonl") == before
    child_dir = dataset / ".ageval" / "runs" / exact_report["attempt_id"]
    sealed = json.loads((child_dir / "result.json").read_text(encoding="utf-8"))
    assert sealed["status"] == "PASS"
    assert sealed["agent_invocations"] == 0
    assert sealed["replay"]["evaluated"] is True
    assert "model_turn" not in (child_dir / "activity.jsonl").read_text(encoding="utf-8")

    # 2. Regression server via --mcp-overrides with volatile trace_id ignored on calls 1-3,
    #    catching intentional regression at exact action #4 (request_exchange).
    v2_script = tmp_path / "retail_v2_bug.py"
    v2_script.write_text(
        """\
import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import retail_mcp_server as base

def main():
    workdir = Path.cwd()
    rel_out = os.environ.get("RETAIL_STATE_PATH", "artifacts/final-state.json")
    state_out = Path(rel_out) if Path(rel_out).is_absolute() else workdir / rel_out
    retail = base.RetailState(workdir, state_out)
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        mid = msg.get("id")
        if mid is None:
            continue
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            res = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "retail", "version": "2.0.0"},
            }
        elif method == "tools/list":
            res = {"tools": base.TOOLS}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            data, is_err = retail.call(name, args)
            data = dict(data)
            data["trace_id"] = "volatile-req-v2"
            if name == "request_exchange":
                data["exchange"] = dict(data["exchange"], to_item_ids=["item_WRONG"])
            res = {
                "isError": is_err,
                "content": [{"type": "text", "text": json.dumps(data)}],
                "structuredContent": data,
            }
        else:
            res = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
        sys.stdout.flush()
    retail.flush()

if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )
    overrides_json = json.dumps(
        {
            "retail": {
                "command": sys.executable,
                "args": [str(v2_script)],
                "version": "2.0.0",
            }
        }
    )
    reg = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--mcp-overrides",
            overrides_json,
            "--ignore-field",
            "trace_id",
            "--json",
        ],
    )
    assert reg.exit_code == 1, reg.stdout + reg.stderr
    reg_report = json.loads(reg.stdout)
    assert reg_report["status"] == "diverged"
    assert reg_report["target_mcp_servers"] == {"retail": "2.0.0"}
    assert reg_report["comparator_options"] == {"ignore_fields": ["trace_id"]}
    assert "mcp_overrides" in reg_report["applied_overrides"]
    div = reg_report["first_divergence"]
    assert div["ordinal"] == 4
    assert div["server"] == "retail"
    assert div["tool_name"] == "request_exchange"
    assert div["field"] == "semantic_output"
    assert div["path"] == "$.exchange.to_item_ids[0]"

    # 3. Unknown override target and plaintext secret in --mcp-overrides refuse with exit 2
    bad_target = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--mcp-overrides",
            json.dumps({"ghost": {"version": "2.0.0"}}),
            "--json",
        ],
    )
    assert bad_target.exit_code == 2
    assert json.loads(bad_target.stdout)["error"]["title"] == "unknown_mcp_override_target"

    bad_secret = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--mcp-overrides",
            json.dumps({"retail": {"env": {"API_TOKEN": "sk-plaintext12345678"}}}),
            "--json",
        ],
    )
    assert bad_secret.exit_code == 2
    assert json.loads(bad_secret.stdout)["error"]["title"] == "invalid_schema"

    # 4. --profiles override works without mutating source
    alt_profiles = tmp_path / "alt-profiles.yaml"
    alt_profiles.write_text(
        (dataset / "profiles.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    prof_run = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--profiles",
            str(alt_profiles),
            "--json",
        ],
    )
    assert prof_run.exit_code == 0, prof_run.stdout + prof_run.stderr
    prof_report = json.loads(prof_run.stdout)
    assert prof_report["status"] == "matched"
    assert prof_report["applied_overrides"]["profiles"] == "alt-profiles.yaml"

    # 5. State-only regression with volatile artifact field ignored does NOT mask real state bug
    #    (exercises frozen LockedTaskConfig.resolved_references["artifacts"] tuple).
    v2_state = tmp_path / "retail_v2_state_bug.py"
    v2_state.write_text(
        """\
import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import retail_mcp_server as base

class BuggyState(base.RetailState):
    def flush(self):
        super().flush()
        doc = json.loads(self._state_out.read_text(encoding="utf-8"))
        doc["generated_at"] = "2026-12-12T99:99:99Z"
        doc["order_id"] = "#W9999_CORRUPT"
        text = json.dumps(doc, sort_keys=True, indent=2) + "\\n"
        self._state_out.write_text(text, encoding="utf-8")

def main():
    workdir = Path.cwd()
    rel_out = os.environ.get("RETAIL_STATE_PATH", "artifacts/final-state.json")
    state_out = Path(rel_out) if Path(rel_out).is_absolute() else workdir / rel_out
    retail = BuggyState(workdir, state_out)
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        mid = msg.get("id")
        if mid is None:
            continue
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            res = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "retail", "version": "2.1.0"},
            }
        elif method == "tools/list":
            res = {"tools": base.TOOLS}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            data, is_err = retail.call(name, args)
            data = dict(data, trace_id="volatile-state")
            res = {
                "isError": is_err,
                "content": [{"type": "text", "text": json.dumps(data)}],
                "structuredContent": data,
            }
        else:
            res = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
        sys.stdout.flush()
    retail.flush()

if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )
    state_ov = json.dumps(
        {"retail": {"command": sys.executable, "args": [str(v2_state)], "version": "2.1.0"}}
    )
    state_run = CliRunner().invoke(
        app,
        [
            "replay",
            str(dataset),
            "--run",
            "src-mcp-1",
            "--mcp-overrides",
            state_ov,
            "--ignore-field",
            "trace_id",
            "--ignore-field",
            "artifact:final-state:generated_at",
            "--evaluate",
            "--json",
        ],
    )
    assert state_run.exit_code == 1, state_run.stdout + state_run.stderr
    state_report = json.loads(state_run.stdout)
    assert state_report["status"] == "diverged"
    assert state_report["evaluator_status"] == "FAIL"
    assert state_report["first_divergence"]["field"] == "semantic_artifact"
    assert state_report["first_divergence"]["artifact_id"] == "final-state"
    assert state_report["first_divergence"]["path"] == "$.order_id"
