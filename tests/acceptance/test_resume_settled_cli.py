"""Public ``ageval run --resume``: a settled Attempt continues in place (#354).

Real CLI on a real local environment against the in-repo loopback gateway. The
prior verdict is archived, a fresh result is sealed, the activity log carries a
resume record, and a saved suite slot reflects the new settlement.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

REPO = Path(__file__).resolve().parents[2]
DEMO = REPO / "examples" / "datasets" / "minimal-demo"
TASK = "tau2-dialog-min"

_SERVICE_SCRIPT: list[tuple[str, dict[str, Any]]] = [
    ("find_customer", {"email": "alex@example.com"}),
    ("get_order", {"order_id": "#W1001"}),
    ("get_product", {"item_id": "item_headphones"}),
    (
        "request_exchange",
        {
            "order_id": "#W1001",
            "from_item_ids": ["item_headphones"],
            "to_item_ids": ["item_headphones_black"],
        },
    ),
    ("done", {"note": "exchange requested"}),
]


def _ageval(env: dict[str, str], *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ageval.cli.main", *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=180,
    )


def _serve_scripted() -> tuple[ThreadingHTTPServer, str]:
    state = {"service": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            tools = body.get("tools") if isinstance(body.get("tools"), list) else []
            if tools:
                idx = min(state["service"], len(_SERVICE_SCRIPT) - 1)
                name, arguments = _SERVICE_SCRIPT[idx]
                state["service"] += 1
                message: dict[str, Any] = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{idx + 1}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                }
            else:
                message = {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "message": (
                                "Hi, I'm Alex. My email is alex@example.com and order "
                                "#W1001 arrived with the wrong color headphones; I want "
                                "the black variant instead."
                            )
                        }
                    ),
                }
            raw = json.dumps({"choices": [{"message": message}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}/v1"


def _profiles(dataset: Path, base: str, *, model: str = "mock") -> Path:
    path = dataset / f"profiles.{model}.yaml"
    rows = []
    for role in ("user", "service"):
        rows += [
            f"  {role}:",
            "    executor: openai-http",
            f"    model: {{id: {model}}}",
            f"    base_url: {base}",
            "    api_key: ${OPENAI_API_KEY}",
            "    extensions:",
            "      - plugin: openai-http",
            "      - plugin: local",
        ]
    path.write_text(
        "\n".join(
            ["format: ageval.profiles/1", "environment: local", "agent_profiles:", *rows, ""]
        ),
        encoding="utf-8",
    )
    return path


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("AGEVAL_OFFLINE_AGENT", None)
    env["OPENAI_API_KEY"] = "ci-loopback-placeholder"
    return env


def _dataset(tmp_path: Path) -> Path:
    return Path(
        shutil.copytree(
            DEMO, tmp_path / "minimal-demo", ignore=shutil.ignore_patterns(".ageval", ".env")
        )
    )


def _attempt_id(result: dict[str, Any]) -> str:
    return Path(str(result.get("evidence_path") or result.get("logs"))).name


def _resume_records(attempt_dir: Path) -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in (attempt_dir / "activity.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [r for r in rows if r.get("kind") == "resume"]


def test_resume_sealed_pass_archives_and_reseals(tmp_path: Path) -> None:
    dataset = _dataset(tmp_path)
    server, base = _serve_scripted()
    profiles = _profiles(dataset, base)
    env = _env()
    try:
        first = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(profiles),
            "--keep-recovery-state",
            "--json",
            cwd=dataset,
        )
        assert first.returncode == 0, (first.stdout, first.stderr)
        result = json.loads(first.stdout)
        assert result["status"] == "PASS"
        attempt_id = _attempt_id(result)
        attempt_dir = dataset / ".ageval" / "runs" / attempt_id
        assert (attempt_dir / "activity.jsonl").is_file()
        assert (attempt_dir / "checkpoints").is_dir()

        # Compose a suite slot naming this Attempt, so the resume must refresh it.
        composed = _ageval(
            env,
            "jobs",
            "compose-suite",
            str(dataset),
            "--run",
            attempt_id,
            "--suite-run",
            "suiterefresh",
            cwd=dataset,
        )
        assert composed.returncode == 0, (composed.stdout, composed.stderr)
        suite_summary = dataset / ".ageval" / "suite-runs" / "suiterefresh" / "summary.json"
        assert suite_summary.is_file()

        resumed = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(profiles),
            "--resume",
            attempt_id,
            "--keep-recovery-state",
            "--json",
            cwd=dataset,
        )
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        out = json.loads(resumed.stdout)
        assert out["status"] == "PASS"
        assert _attempt_id(out) == attempt_id
        # Prior verdict archived in place; a fresh result.json is sealed.
        archived = attempt_dir / "result.sealed-1.json"
        assert archived.is_file()
        assert json.loads(archived.read_text(encoding="utf-8"))["status"] == "PASS"
        assert (attempt_dir / "result.json").is_file()
        records = _resume_records(attempt_dir)
        assert len(records) == 1
        payload = records[0]["payload"]
        assert payload["previous_status"] == "PASS"
        assert payload["archived_result"] == "result.sealed-1.json"
        assert payload["lock_changed"] is False
        assert payload["locked_config_digest"] == payload["resumed_under_digest"]
        # The suite slot naming the Attempt reflects the new settlement.
        suite_doc = json.loads(suite_summary.read_text(encoding="utf-8"))
        slot = next(a for a in suite_doc["attempts"] if a["run_id"] == attempt_id)
        assert slot["status"] == "PASS"
        assert suite_doc["counts"]["pass"] == 1
        assert suite_doc["exit_code"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_resume_lock_change_requires_opt_in(tmp_path: Path) -> None:
    dataset = _dataset(tmp_path)
    server, base = _serve_scripted()
    profiles = _profiles(dataset, base, model="mock")
    changed = _profiles(dataset, base, model="mock-other")
    env = _env()
    try:
        first = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(profiles),
            "--keep-recovery-state",
            "--json",
            cwd=dataset,
        )
        assert first.returncode == 0, (first.stdout, first.stderr)
        attempt_id = _attempt_id(json.loads(first.stdout))
        attempt_dir = dataset / ".ageval" / "runs" / attempt_id

        refused = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(changed),
            "--resume",
            attempt_id,
            "--keep-recovery-state",
            "--json",
            cwd=dataset,
        )
        assert refused.returncode == 2
        assert json.loads(refused.stdout)["error"]["title"] == "locked_config_mismatch"
        assert (attempt_dir / "result.json").is_file()
        assert not (attempt_dir / "result.sealed-1.json").exists()

        accepted = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(changed),
            "--resume",
            attempt_id,
            "--accept-lock-change",
            "--keep-recovery-state",
            "--json",
            cwd=dataset,
        )
        assert accepted.returncode == 0, (accepted.stdout, accepted.stderr)
        out = json.loads(accepted.stdout)
        assert out["status"] == "PASS"
        resume_doc = out["resume"]
        assert resume_doc["lock_changed"] is True
        assert resume_doc["locked_config_digest"] != resume_doc["resumed_under_digest"]
        assert (attempt_dir / "result.sealed-1.json").is_file()
        payload = _resume_records(attempt_dir)[-1]["payload"]
        assert payload["lock_changed"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_default_prune_still_drops_recovery_bundle(tmp_path: Path) -> None:
    dataset = _dataset(tmp_path)
    server, base = _serve_scripted()
    profiles = _profiles(dataset, base)
    env = _env()
    try:
        first = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(profiles),
            "--json",
            cwd=dataset,
        )
        assert first.returncode == 0, (first.stdout, first.stderr)
        attempt_id = _attempt_id(json.loads(first.stdout))
        attempt_dir = dataset / ".ageval" / "runs" / attempt_id
        # Without --keep-recovery-state the settled bundle is pruned as before.
        assert not (attempt_dir / "activity.jsonl").exists()
        assert not (attempt_dir / "checkpoints").exists()

        refused = _ageval(
            env,
            "run",
            str(dataset),
            "--task",
            TASK,
            "--profiles",
            str(profiles),
            "--resume",
            attempt_id,
            "--json",
            cwd=dataset,
        )
        assert refused.returncode == 2
        assert json.loads(refused.stdout)["error"]["title"] == "activity_log_missing"
    finally:
        server.shutdown()
        server.server_close()
