"""Remote checkpoint deltas and probe parsing. No cloud credentials required."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from ageval.attempt.recover import capture_box, publish_environment_handle
from ageval.environments import remote_state
from ageval.environments.protocol import BoxSpec, EnvironmentFailure, ExecResult
from ageval.environments.remote_state import (
    CHECKPOINT_SYNC_NAME,
    CHECKPOINT_SYNC_SCRIPT,
    apply_checkpoint_tar,
    parse_state_document,
    push_restored_tree,
    wrapper_line,
)
from ageval.evidence.activity_log import ActivityLog
from ageval.plugins.contrib.daytona.host import DaytonaHost
from ageval.plugins.contrib.e2b.host import E2BHost, attempt_tree_command
from ageval.plugins.contrib.local.host import LocalHost
from ageval.plugins.contrib.ssh.host import SSHHost
from ageval.runtime.activity_bridge import activity_usage as _activity_usage


def _spec(tmp_path: Path) -> BoxSpec:
    return BoxSpec(attempt_root=tmp_path, task_root=tmp_path, repo_root=tmp_path)


def test_dump_document_marks_an_inflight_pid_busy() -> None:
    raw = json.dumps(
        {
            "nonce": "nce_1",
            "cursor": {"seq": 4, "request_id": "seq_4"},
            "inflight_pid": 42,
            "inflight_request": "call_1",
            "last_exit": None,
        }
    )
    status = parse_state_document(raw)
    assert status.status == "busy"
    assert status.nonce == "nce_1"
    assert status.cursor_seq == 4
    assert status.inflight_request_id == "call_1"


def test_checkpoint_script_packs_only_changed_files(tmp_path: Path) -> None:
    root = tmp_path / "attempt"
    (root / "workspace").mkdir(parents=True)
    (root / "workspace" / "note.txt").write_text("one\n", encoding="utf-8")
    script = tmp_path / "checkpoint_sync.py"
    script.write_text(CHECKPOINT_SYNC_SCRIPT, encoding="utf-8")
    env = os.environ.copy()
    env["AGEVAL_BOX_ROOT"] = str(root)
    env["AGEVAL_STATE_DIR"] = str(root / "state")
    out = tmp_path / "delta.tar"
    first = subprocess.run(
        [sys.executable, str(script), "pack", str(out)],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert first.returncode == 0, first.stderr
    box = tmp_path / "box"
    assert apply_checkpoint_tar(box, out.read_bytes()) == 1
    assert (box / "workspace" / "note.txt").read_text(encoding="utf-8") == "one\n"
    second = subprocess.run(
        [sys.executable, str(script), "pack", str(out)],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert second.returncode == 0, second.stderr
    assert apply_checkpoint_tar(tmp_path / "again", out.read_bytes()) == 0


def test_remote_probe_without_a_handle_is_absent(tmp_path: Path) -> None:
    e2b = E2BHost(spec=_spec(tmp_path / "e2b"))
    daytona = DaytonaHost(spec=_spec(tmp_path / "daytona"))
    ssh = SSHHost(spec=_spec(tmp_path / "ssh"), options={"host": "example.invalid"})
    assert asyncio.run(e2b.probe({})).status == "absent"
    assert asyncio.run(daytona.probe({})).status == "absent"
    assert asyncio.run(ssh.probe({})).status == "absent"
    assert e2b.runtime_handle() == {}
    assert daytona.runtime_handle() == {}


def test_dead_inflight_pid_is_idle_and_keeps_last_exit(tmp_path: Path) -> None:
    root = tmp_path / "attempt"
    state = root / "state"
    state.mkdir(parents=True)
    (state / "nonce").write_text("nce_9", encoding="utf-8")
    (state / "inflight.pid").write_text("99999999\n", encoding="utf-8")
    (state / "inflight.request").write_text("call_9", encoding="utf-8")
    (state / "last_exit.json").write_text(
        json.dumps({"request_id": "call_8", "exit_code": 0, "stdout": "ok", "stderr": ""}),
        encoding="utf-8",
    )
    script = tmp_path / "checkpoint_sync.py"
    script.write_text(CHECKPOINT_SYNC_SCRIPT, encoding="utf-8")
    env = os.environ.copy()
    env["AGEVAL_BOX_ROOT"] = str(root)
    env["AGEVAL_STATE_DIR"] = str(root / "state")
    dumped = subprocess.run(
        [sys.executable, str(script), "dump"],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert dumped.returncode == 0, dumped.stderr
    status = parse_state_document(dumped.stdout)
    assert status.status == "idle"
    assert status.last_exit is not None
    assert status.last_exit["request_id"] == "call_8"
    assert status.inflight_request_id is None


def test_ssh_probe_and_attach_cover_directory_and_container(tmp_path: Path) -> None:
    host = SSHHost(spec=_spec(tmp_path), options={"host": "example.invalid"})
    payload = json.dumps(
        {
            "nonce": "nce_2",
            "cursor": {"seq": 3, "request_id": "seq_3"},
            "inflight_pid": None,
            "inflight_request": "",
            "last_exit": {"request_id": "call_2", "exit_code": 0, "stdout": "", "stderr": ""},
        }
    )

    async def fake_ssh(argv, *, timeout_sec):
        del argv, timeout_sec
        return ExecResult(exit_code=0, stdout=payload)

    host._ssh = fake_ssh  # type: ignore[method-assign]
    directory = asyncio.run(
        host.probe({"host": "remote.example", "remote_root": "/tmp/ageval-a", "user": "me"})
    )
    assert directory.status == "idle"
    assert directory.last_exit is not None
    assert directory.last_exit["request_id"] == "call_2"
    asyncio.run(
        host.attach(
            {
                "host": "remote.example",
                "remote_root": "/tmp/ageval-a",
                "user": "me",
                "container_id": "cid-1",
            }
        )
    )
    handle = host.runtime_handle()
    assert handle["remote_root"] == "/tmp/ageval-a"
    assert handle["container_id"] == "cid-1"
    assert host._started is True


def test_ssh_mirror_checkpoint_from_a_running_loop(tmp_path: Path) -> None:
    blob = BytesIO()
    payload = b"kept\n"
    with tarfile.open(fileobj=blob, mode="w") as archive:
        info = tarfile.TarInfo(name="workspace/note.txt")
        info.size = len(payload)
        archive.addfile(info, BytesIO(payload))
    packed = blob.getvalue()
    host = SSHHost(spec=_spec(tmp_path), options={"host": "example.invalid"})
    host._started = True
    host._host = "remote.example"
    host._remote_root = "/tmp/ageval-a"

    async def fake_ssh(argv, *, timeout_sec):
        del timeout_sec
        assert argv[-2:] == ["pack", "/tmp/.ageval-state/delta.tar"]
        return ExecResult(exit_code=0, stdout="")

    async def fake_scp(source, dest, *, recursive):
        del recursive
        assert source == "remote.example:/tmp/.ageval-state/delta.tar"
        Path(dest).write_bytes(packed)
        return ExecResult(exit_code=0, stdout="")

    host._ssh = fake_ssh  # type: ignore[method-assign]
    host._scp = fake_scp  # type: ignore[method-assign]
    box = tmp_path / "box"
    box.mkdir()

    async def on_loop() -> None:
        host.mirror_checkpoint(box)

    asyncio.run(on_loop())
    assert (box / "workspace" / "note.txt").read_text(encoding="utf-8") == "kept\n"
    assert not (box / "delta.tar").exists()


def test_e2b_attach_reuses_the_connected_sandbox(tmp_path: Path, monkeypatch) -> None:
    payload = json.dumps(
        {
            "nonce": "nce_3",
            "cursor": {"seq": 1, "request_id": "seq_1"},
            "inflight_pid": None,
            "inflight_request": "",
            "last_exit": {"request_id": "call_3", "exit_code": 0, "stdout": "hi", "stderr": ""},
        }
    )

    class Files:
        def make_dir(self, path: str) -> None:
            del path

        def write(self, path: str, data: str) -> None:
            del path, data

    class Commands:
        def run(self, line: str, **kwargs: object):
            del line, kwargs
            return type("R", (), {"exit_code": 0, "stdout": payload, "stderr": ""})()

    class Sandbox:
        sandbox_id = "sbx_1"
        files = Files()
        commands = Commands()

        @staticmethod
        def connect(sid: str) -> Sandbox:
            assert sid == "sbx_1"
            return Sandbox()

    monkeypatch.setattr(
        "ageval.plugins.contrib.e2b.host._import_sdk",
        lambda: type("SDK", (), {"Sandbox": Sandbox})(),
    )
    host = E2BHost(spec=_spec(tmp_path))
    status = asyncio.run(host.probe({"sandbox_id": "sbx_1"}))
    assert status.status == "idle"
    assert status.last_exit is not None
    assert status.last_exit["stdout"] == "hi"
    asyncio.run(host.attach({"sandbox_id": "sbx_1"}))
    assert host.runtime_handle() == {"sandbox_id": "sbx_1"}
    assert host._started is True


def test_daytona_probe_reads_last_exit(tmp_path: Path) -> None:
    payload = json.dumps(
        {
            "nonce": "nce_4",
            "cursor": {"seq": 2, "request_id": "seq_2"},
            "inflight_pid": None,
            "inflight_request": "",
            "last_exit": {"request_id": "call_4", "exit_code": 0, "stdout": "", "stderr": ""},
        }
    )

    class Process:
        def exec(self, line: str, **kwargs: object):
            del line, kwargs
            return type("R", (), {"result": payload, "exit_code": 0})()

    class Files:
        def upload_file(self, data: bytes, path: str) -> None:
            del data, path

    sandbox = type("Box", (), {"id": "day_1", "process": Process(), "fs": Files()})()

    class Client:
        def get(self, sid: str):
            assert sid == "day_1"
            return sandbox

    host = DaytonaHost(spec=_spec(tmp_path))
    host._connect_client = lambda: Client()  # type: ignore[method-assign]
    status = asyncio.run(host.probe({"sandbox_id": "day_1"}))
    assert status.status == "idle"
    assert status.last_exit is not None
    assert status.last_exit["request_id"] == "call_4"
    asyncio.run(host.attach({"sandbox_id": "day_1"}))
    assert host.runtime_handle() == {"sandbox_id": "day_1"}


def test_push_restored_tree_uploads_workspace_and_state(tmp_path: Path) -> None:
    box = tmp_path / "box"
    (box / "workspace").mkdir(parents=True)
    (box / "workspace" / "note.txt").write_text("kept\n", encoding="utf-8")
    state = box.parent / "state"
    state.mkdir()
    (state / "nonce").write_text("nce\n", encoding="utf-8")
    seen: list[tuple[Path, str]] = []

    class Host:
        async def upload(self, source: Path, dest: str, service: str | None = None) -> None:
            del service
            seen.append((source, dest))

    asyncio.run(push_restored_tree(Host(), box))
    assert (box / "workspace", "/attempt/workspace") in seen
    assert (state, "/tmp/.ageval-state") in seen


def test_e2b_attempt_tree_is_writable_by_the_sandbox_user() -> None:
    command = attempt_tree_command()
    assert "/tmp/.ageval-state" in command
    assert "chmod -R a+rwx /attempt &&" not in command
    assert "chmod -R a+rwx /attempt)" not in command


def test_activity_usage_seals_reported_counts_and_keeps_absence() -> None:
    assert _activity_usage(None) is None
    sealed = _activity_usage({"prompt_tokens": 3, "completion_tokens": 1})
    assert sealed is not None
    assert sealed["prompt_tokens"] == 3
    assert sealed["completion_tokens"] == 1


def test_capture_box_creates_a_remote_tree_and_syncs_the_cursor(tmp_path: Path) -> None:
    log = ActivityLog.open(tmp_path / "activity.jsonl")
    log.append(
        request_id="attempt",
        kind="attempt",
        status="completed",
        payload={
            "run_id": "run",
            "trial_id": "trial",
            "attempt_id": "attempt",
            "task_id": "hello",
            "attempt_index": 0,
            "suite_run_id": None,
            "locked_config_digest": "digest",
            "environment_kind": "e2b",
            "environment_nonce": "nce_9",
            "environment_handle": None,
        },
    )
    mirrored: list[Path] = []
    synced: list[bool] = []

    class Evidence:
        root = tmp_path

        def path(self, rel: str) -> Path:
            return tmp_path / rel

    class Host:
        def mirror_checkpoint(self, dest: Path) -> None:
            mirrored.append(dest)

        def sync_box_state(self, state: Path) -> None:
            synced.append((state / "cursor.json").is_file())

        def runtime_handle(self) -> dict[str, str]:
            return {"sandbox_id": "sbx"}

    ctx = SimpleNamespace(evidence=Evidence(), host=Host(), checkpoints=None, activity=log)
    assert capture_box(ctx, 1) == 1
    assert mirrored and mirrored[0].is_dir()
    assert synced == [True]
    publish_environment_handle(ctx)
    nonce = tmp_path / "state" / "nonce"
    assert nonce.read_text(encoding="utf-8") == "nce_9"
    assert len(synced) == 2


def test_wrap_tees_stdout_into_last_exit(tmp_path: Path) -> None:
    script = tmp_path / "checkpoint_sync.py"
    script.write_text(CHECKPOINT_SYNC_SCRIPT, encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    env = os.environ.copy()
    env["AGEVAL_STATE_DIR"] = str(state)
    running = subprocess.Popen(
        [
            sys.executable,
            str(script),
            "wrap",
            "call_live",
            sys.executable,
            "-u",
            "-c",
            "print('partial', flush=True); import time; time.sleep(30)",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 5
        text = ""
        while time.monotonic() < deadline:
            path = state / "inflight.output"
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            if "partial" in text and (state / "inflight.pid").is_file():
                break
            time.sleep(0.05)
        else:
            raise AssertionError(text)
        assert "partial" in text
    finally:
        running.terminate()
        running.wait(timeout=5)

    done = subprocess.run(
        [sys.executable, str(script), "wrap", "call_1", "echo", "hi"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert "hi" in done.stdout
    last = json.loads((state / "last_exit.json").read_text(encoding="utf-8"))
    assert last["request_id"] == "call_1"
    assert last["exit_code"] == 0
    assert "hi" in last["stdout"]
    assert not (state / "inflight.pid").is_file()


def test_wrapper_line_preserves_multiline_and_metachars_under_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dash = shutil.which("dash")
    if dash is None:
        pytest.fail("install dash (brew install dash); macOS sh is bash and does not match CI")
    state = tmp_path / "state dir"
    state.mkdir()
    (state / CHECKPOINT_SYNC_NAME).write_text(CHECKPOINT_SYNC_SCRIPT, encoding="utf-8")
    monkeypatch.setattr(remote_state, "_STATE", str(state))
    env = os.environ.copy()
    env["AGEVAL_STATE_DIR"] = str(state)
    env["OUTER_SECRET"] = "LEAKED"

    multiline_cmd = "python3 -c 'print(1)\nprint(2)'"
    multiline = subprocess.run(
        [dash, "-c", wrapper_line("req_multi", multiline_cmd)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert multiline.returncode == 0, multiline.stderr
    assert multiline.stdout == "1\n2\n"
    last_multi = json.loads((state / "last_exit.json").read_text(encoding="utf-8"))
    assert last_multi["request_id"] == "req_multi"
    assert last_multi["stdout"] == "1\n2\n"

    req_id = "req 'q' $(echo BAD) $OUTER_SECRET"
    metachar_cmd = (
        "printf '%s|%s|%s|%s\\n' '$OUTER_SECRET' '$(echo INJECTED)' '`echo BACKTICK`' 'a\"b'"
    )
    quoted = subprocess.run(
        [dash, "-c", wrapper_line(req_id, metachar_cmd)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert quoted.returncode == 0, quoted.stderr
    expected = '$OUTER_SECRET|$(echo INJECTED)|`echo BACKTICK`|a"b\n'
    assert quoted.stdout == expected
    last_quoted = json.loads((state / "last_exit.json").read_text(encoding="utf-8"))
    assert last_quoted["request_id"] == req_id
    assert last_quoted["stdout"] == expected


@pytest.mark.parametrize(
    "lookalike",
    ["/attempt-logs/out.json", "/attempts/report.txt", "/attempt-evil/foo"],
)
def test_local_and_ssh_reject_attempt_prefix_lookalikes(tmp_path: Path, lookalike: str) -> None:
    local = LocalHost(spec=_spec(tmp_path / "local"))
    ssh = SSHHost(spec=_spec(tmp_path / "ssh"), options={"host": "example.invalid"})
    assert local.host_path("/attempt") == local.root
    assert local.host_path("/attempt/workspace/a.txt") == local.root / "workspace" / "a.txt"
    assert ssh._remote_path("/attempt") == ssh._remote_root
    assert ssh._remote_path("/attempt/workspace/a.txt") == f"{ssh._remote_root}/workspace/a.txt"

    with pytest.raises(EnvironmentFailure) as local_err:
        local.host_path(lookalike)
    assert local_err.value.kind == "environment_path_invalid"

    with pytest.raises(EnvironmentFailure) as ssh_err:
        ssh._remote_path(lookalike)
    assert ssh_err.value.kind == "environment_path_invalid"
