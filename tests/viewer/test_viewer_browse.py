"""Viewer helpers + HTTP surface (Jobs API + SPA; no package-file browser)."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from ageval.application.local_jobs.display import commands_for
from ageval.viewer.server import make_handler, serve_viewer

REPO = Path(__file__).resolve().parents[2]
SUITE = REPO / "tests" / "fixtures" / "datasets" / "suite-min"


def test_commands_include_run_task() -> None:
    cmds = commands_for(SUITE, task_id="alpha")
    assert "ageval run" in cmds["run_task"]
    assert "--task alpha" in cmds["run_task"]
    assert "ageval lock" in cmds["lock_task"]


def test_serve_viewer_bind_in_use_includes_host_port(tmp_path: Path) -> None:
    """Port conflict must name the bind address (OS strerror often omits it)."""
    assets = _minimal_spa(tmp_path)
    holder = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(SUITE, assets))
    host, port = holder.server_address[:2]
    thread = threading.Thread(target=holder.serve_forever, daemon=True)
    thread.start()
    try:
        want_url = f"http://{host}:{port}/"
        with (
            patch("ageval.viewer.server.static_dir", return_value=assets),
            pytest.raises(OSError, match=r"address already in use: http://") as ei,
        ):
            serve_viewer(
                SUITE,
                host=str(host),
                port=int(port),
                open_browser=False,
                block=False,
            )
        msg = str(ei.value)
        assert want_url in msg
        assert "--port" in msg
    finally:
        holder.shutdown()
        holder.server_close()


def _minimal_spa(tmp_path: Path) -> Path:
    """CI-safe SPA shell (no Vite build required)."""
    root = tmp_path / "spa"
    root.mkdir()
    (root / "index.html").write_text(
        "<!doctype html><html><head><title>ageval Viewer</title></head>"
        '<body><div id="root"></div></body></html>\n',
        encoding="utf-8",
    )
    (root / "assets").mkdir()
    (root / "assets" / "app.js").write_text("// test stub\n", encoding="utf-8")
    return root


@pytest.fixture()
def viewer_server(tmp_path: Path):
    assets = _minimal_spa(tmp_path)
    handler = make_handler(SUITE, assets)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


def _get_json(url: str) -> dict:
    with urlopen(url, timeout=5) as resp:  # noqa: S310 — local test server
        return json.loads(resp.read().decode("utf-8"))


def test_http_health_jobs_and_spa(viewer_server: str) -> None:
    base = viewer_server
    health = _get_json(f"{base}/api/health")
    assert health["ok"] is True
    assert health["service"] == "ageval-viewer"

    jobs_payload = _get_json(f"{base}/api/jobs")
    assert "items" in jobs_payload
    assert jobs_payload["count"] >= 0
    assert "commands" in jobs_payload


def test_serve_viewer_dev_skips_spa_bundle(tmp_path: Path) -> None:
    from ageval.viewer.server import serve_viewer

    info = serve_viewer(
        SUITE,
        host="127.0.0.1",
        port=0,
        open_browser=False,
        block=False,
        dev=True,
        open_path="/jobs/demo",
        ui_port=5173,
    )
    try:
        assert info["dev"] is True
        assert info["open_path"] == "/jobs/demo"
        assert info["ui_url"].endswith("/jobs/demo")
        # Vite was not started (block=False) — do not advertise :5173.
        assert info["ui_started"] is False
        assert info["ui_reason"] == "skipped"
        assert ":5173" not in info["ui_url"]
        with urlopen(f"{info['api_url']}api/health", timeout=5) as resp:  # noqa: S310
            health = json.loads(resp.read().decode("utf-8"))
        assert health["ok"] is True
        with urlopen(info["api_url"], timeout=5) as resp:  # noqa: S310
            body = json.loads(resp.read().decode("utf-8"))
        assert body.get("dev") is True
    finally:
        info["server"].shutdown()


def test_normalize_open_path_rejects_urls() -> None:
    from ageval.viewer.server import normalize_open_path

    assert normalize_open_path("jobs/x") == "/jobs/x"
    with pytest.raises(Exception, match="invalid open path"):
        normalize_open_path("http://evil.example/")


def test_http_removed_package_browse_404(viewer_server: str) -> None:
    """Old package-file browse endpoints are not part of the product surface."""
    for path in (
        "/api/dataset",
        "/api/commands",
        "/api/tasks/alpha",
        "/api/tasks/alpha/tree",
        "/api/tasks/alpha/file?path=task.yaml",
    ):
        with pytest.raises(HTTPError) as ei:
            urlopen(f"{viewer_server}{path}", timeout=5)  # noqa: S310
        assert ei.value.code == 404


def test_http_jobs_and_task_endpoints_backed_by_sqlite_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    import ageval.evidence.index as index_mod
    from ageval.evidence.locators import default_index_path
    from ageval.viewer import trials

    db = tmp_path / "db"
    shutil.copytree(SUITE, db, ignore=shutil.ignore_patterns(".ageval"))
    suite_dir = db / ".ageval" / "suite-runs" / "suite_http_001"
    suite_dir.mkdir(parents=True)
    (suite_dir / "summary.json").write_text(
        json.dumps(
            {
                "schema": "ageval.suite.summary/1",
                "suite_run_id": "suite_http_001",
                "dataset_id": "test/suite-min",
                "dataset_version": "0.1.0",
                "created_at": "2026-08-20T10:00:00Z",
                "tasks": [{"task_id": "alpha", "status": "PASS", "score": 1.0, "run_id": "run_h1"}],
                "task_refs": [
                    {"task_id": "alpha", "status": "PASS", "score": 1.0, "run_id": "run_h1"}
                ],
                "metrics": {"pass_rate": 1.0, "mean_score": 1.0, "n_tasks": 1, "n_pass": 1},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    for rid, task_id in (("run_h1", "alpha"), ("run_standalone", "beta")):
        run_dir = db / ".ageval" / "runs" / rid
        run_dir.mkdir(parents=True)
        (run_dir / "lock.json").write_text(
            json.dumps(
                {"task_id": task_id, "dataset_id": "test/suite-min", "dataset_version": "0.1.0"}
            )
            + "\n",
            encoding="utf-8",
        )
        (run_dir / "result.json").write_text(
            json.dumps({"task_id": task_id, "status": "PASS", "score": 1.0}) + "\n",
            encoding="utf-8",
        )

    assets = _minimal_spa(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db, assets))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        first_jobs = _get_json(f"{base}/api/jobs")
        first_detail = _get_json(f"{base}/api/jobs/suite_http_001")
        first_single = _get_json(f"{base}/api/jobs/run_standalone")
        first_task = trials.list_task_trials(db, "suite_http_001", "alpha")
        assert default_index_path(db).is_file()
        assert first_jobs["count"] == 2
        suite_item = next(i for i in first_jobs["items"] if i["job_id"] == "suite_http_001")
        assert "task_refs" not in suite_item
        assert "per_task" not in suite_item["metrics"]
        chart_jobs = _get_json(f"{base}/api/jobs?include=chart_refs")
        chart_suite = next(i for i in chart_jobs["items"] if i["job_id"] == "suite_http_001")
        assert [r["task_id"] for r in chart_suite["task_refs"]] == ["alpha"]
        assert "per_task" not in chart_suite["metrics"]
        paged_jobs = _get_json(f"{base}/api/jobs?page=1&page_size=1&sort=job_name&dir=asc")
        assert paged_jobs["total"] == 2
        assert paged_jobs["page"] == 1
        assert paged_jobs["page_size"] == 1
        assert paged_jobs["count"] == 1
        assert paged_jobs["facets"]["kind"] == ["single", "suite"]
        assert first_detail["task_count"] == 1
        assert "per_task" in first_detail["job"]["metrics"]
        assert first_single["task_count"] == 1
        assert first_task["trials"][0]["has_evidence"] is True

        reads: list[Path] = []
        scans: list[str] = []
        real_read = index_mod._read_json_dict
        real_scan_attempts = index_mod._scan_attempt_dirs_on_disk

        def _spy(path: Path) -> tuple[bool, dict[str, object] | None]:
            reads.append(path)
            return real_read(path)

        def _spy_scan(*args: object, **kwargs: object) -> dict[str, tuple[Path, int]]:
            scans.append("attempts")
            return real_scan_attempts(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(index_mod, "_read_json_dict", _spy)
        monkeypatch.setattr(index_mod, "_scan_attempt_dirs_on_disk", _spy_scan)
        assert _get_json(f"{base}/api/jobs") == first_jobs
        assert scans == []
        assert _get_json(f"{base}/api/jobs/suite_http_001") == first_detail
        assert _get_json(f"{base}/api/jobs/run_standalone") == first_single
        assert (
            trials.list_task_trials(db, "suite_http_001", "alpha")["trials"][0]["has_evidence"]
            is True
        )
        assert reads == []

        default_index_path(db).unlink()
        assert _get_json(f"{base}/api/jobs") == first_jobs
        assert default_index_path(db).is_file()
        assert len(reads) > 0
        assert len(scans) > 0
    finally:
        server.shutdown()
        server.server_close()


def test_overlay_file_redacts_secrets_rejects_credentials_and_caps_reads(tmp_path: Path) -> None:
    from ageval.config.errors import ConfigError
    from ageval.viewer.overlays import list_overlay_files, read_overlay_file
    from ageval.viewer.trials.constants import MAX_FILE_BYTES

    overlays = tmp_path / "overlays"
    (overlays / "cfg").mkdir(parents=True)
    (overlays / "cfg" / ".env").write_text("API_KEY=sk-secret-value-999\n", encoding="utf-8")
    (overlays / "cfg" / ".env.local").write_text("TOKEN=ghp_supersecret12345\n", encoding="utf-8")
    (overlays / "cfg" / ".env.example").write_text("API_KEY=${API_KEY}\n", encoding="utf-8")
    (overlays / "cfg" / "credentials").mkdir()
    (overlays / "cfg" / "credentials" / "token.txt").write_text("plain-cred\n", encoding="utf-8")
    (overlays / "cfg" / "alias.txt").symlink_to(overlays / "cfg" / ".env")
    (overlays / "cfg" / "blob.bin").write_bytes(
        b"\x89PNG\x00\x01" + b"\xff" * (MAX_FILE_BYTES + 64)
    )
    (overlays / "cfg" / "disguised.txt").write_bytes(b"head\x00" + b"x" * (MAX_FILE_BYTES + 64))
    (overlays / "cfg" / "big.txt").write_text("a" * (MAX_FILE_BYTES + 128), encoding="utf-8")

    prefixes = ["overlays/cfg"]
    listed = list_overlay_files(tmp_path, prefixes)
    listed_paths = {item["path"] for item in listed["items"]}
    assert "overlays/cfg/credentials/token.txt" not in listed_paths
    assert "overlays/cfg/.env.example" in listed_paths

    for secret_rel in ("overlays/cfg/.env", "overlays/cfg/.env.local", "overlays/cfg/alias.txt"):
        redacted = read_overlay_file(tmp_path, secret_rel, prefixes)
        assert redacted["encoding"] == "redacted"
        assert redacted["content"] is None
        assert redacted["truncated"] is False
        assert "sk-secret" not in json.dumps(redacted)
        assert "ghp_supersecret" not in json.dumps(redacted)

    example = read_overlay_file(tmp_path, "overlays/cfg/.env.example", prefixes)
    assert example["encoding"] == "utf-8"
    assert example["content"] == "API_KEY=${API_KEY}\n"
    assert example["truncated"] is False

    with pytest.raises(ConfigError, match="credentials are not served"):
        read_overlay_file(tmp_path, "overlays/cfg/credentials/token.txt", prefixes)

    binary = read_overlay_file(tmp_path, "overlays/cfg/blob.bin", prefixes)
    assert binary["encoding"] == "binary"
    assert binary["content"] is None
    assert binary["truncated"] is False
    assert binary["size"] == MAX_FILE_BYTES + 70

    disguised = read_overlay_file(tmp_path, "overlays/cfg/disguised.txt", prefixes)
    assert disguised["encoding"] == "binary"
    assert disguised["content"] is None
    assert disguised["truncated"] is False

    big = read_overlay_file(tmp_path, "overlays/cfg/big.txt", prefixes)
    assert big["encoding"] == "utf-8"
    assert big["truncated"] is True
    assert big["size"] == MAX_FILE_BYTES + 128
    assert len(big["content"]) == MAX_FILE_BYTES
    assert str(MAX_FILE_BYTES) in big["note"]


def test_http_malformed_content_length_returns_400(viewer_server: str) -> None:
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(viewer_server)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80

    def _raw_post(header_lines: str) -> tuple[int, dict[str, object]]:
        raw_req = (
            f"POST /api/jobs/demo/share HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"{header_lines}"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")
        with socket.create_connection((host, port), timeout=5) as sock:
            sock.sendall(raw_req)
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("ascii")
        status_code = int(status_line.split()[1])
        return status_code, json.loads(body.decode("utf-8"))

    for bad_headers in (
        "Content-Length: not-a-number\r\n",
        "Content-Length: -5\r\n",
        "Content-Length: 4\r\nContent-Length: 8\r\n",
    ):
        status, payload = _raw_post(bad_headers)
        assert status == 400
        assert payload["error"] == "invalid_request"

    # Server stays healthy after malformed requests.
    assert _get_json(f"{viewer_server}/api/health")["ok"] is True
