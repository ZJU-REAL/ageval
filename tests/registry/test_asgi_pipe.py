"""ASGI pipe shares Route.access + *Service; workers do not starve health."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pytest
from services.registry.app import build_default_state
from services.registry.asgi import build_asgi_app
from services.registry.http.dispatch import RegistryHttpApi

from ageval.registry.archive import MEDIA_TYPE, build_archive
from ageval.registry.client import RegistryClient
from ageval.registry.digest import compute_package_digest

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "fixtures" / "datasets" / "publish-min"


def _asgi_call(
    app: object,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, bytes]:
    header_list = [
        (k.lower().encode("latin1"), v.encode("latin1")) for k, v in (headers or {}).items()
    ]
    if body and not any(k == b"content-length" for k, _ in header_list):
        header_list.append((b"content-length", str(len(body)).encode("latin1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": header_list,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80),
    }
    messages: list[dict[str, object]] = []
    sent = False

    async def receive() -> dict[str, object]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    import asyncio

    asyncio.run(app(scope, receive, send))  # type: ignore[operator]
    start = next(m for m in messages if m["type"] == "http.response.start")
    chunks = [m["body"] for m in messages if m["type"] == "http.response.body"]
    raw = b"".join(c if isinstance(c, bytes) else b"" for c in chunks)
    return int(start["status"]), raw  # type: ignore[arg-type]


def test_asgi_health_and_json(tmp_path: Path) -> None:
    state, token = build_default_state(tmp_path / "data", bootstrap_token="asgi", memory_blob=True)
    app = build_asgi_app(state)
    status, raw = _asgi_call(app, "GET", "/health")
    assert status == 200
    assert json.loads(raw.decode())["ok"] is True
    status, raw = _asgi_call(
        app,
        "GET",
        "/v1/orgs",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    payload = json.loads(raw.decode())
    assert "items" in payload


def test_asgi_multipart_uses_stream_not_full_body() -> None:
    src = Path(__file__).resolve().parents[2] / "services" / "registry" / "asgi.py"
    text = src.read_text(encoding="utf-8")
    assert "request.stream()" in text
    assert "multipart/form-data" in text


def test_http_api_matches_asgi_health(tmp_path: Path) -> None:
    state, _token = build_default_state(tmp_path / "d", bootstrap_token="t", memory_blob=True)
    api = RegistryHttpApi(state)
    result = api.dispatch(method="GET", path="/health", headers={}, body=io.BytesIO())
    assert result.status == 200
    assert json.loads(result.body.decode())["service"] == "ageval-registry"


def test_oauth_web_state_persists_across_worker_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.registry.auth import service as auth_service
    from services.registry.auth.oauth_github import GitHubIdentity
    from services.registry.auth.tokens import (
        CONSUME_OAUTH_STATE,
        UPSERT_OAUTH_STATE,
        SqliteTokenStore,
    )
    from services.registry.db.dialect import pg_sql

    assert "?" not in pg_sql(UPSERT_OAUTH_STATE)
    assert "?" not in pg_sql(CONSUME_OAUTH_STATE)

    monkeypatch.setenv("AGEVAL_GITHUB_CLIENT_ID", "client-id")
    monkeypatch.setenv("AGEVAL_GITHUB_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(auth_service, "exchange_web_code", lambda **_kw: "gho_live")
    monkeypatch.setattr(
        auth_service,
        "fetch_user",
        lambda _tok: GitHubIdentity(login="octocat", id=42, name="Octo Cat"),
    )

    data = tmp_path / "shared-reg"
    worker_a, _ = build_default_state(data, bootstrap_token="boot", memory_blob=True)
    worker_b, _ = build_default_state(data, bootstrap_token="boot", memory_blob=True)
    app_a = build_asgi_app(worker_a)
    app_b = build_asgi_app(worker_b)
    redirect_uri = "http://127.0.0.1:8080/login/callback"

    # Worker A issues state; Worker B completes callback with separate in-memory state.
    start_status, start_raw = _asgi_call(
        app_a,
        "POST",
        "/v1/auth/github/web/start",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"redirect_uri": redirect_uri}).encode(),
    )
    assert start_status == 200
    state_tok = json.loads(start_raw.decode())["state"]
    assert state_tok

    cb_status, cb_raw = _asgi_call(
        app_b,
        "POST",
        "/v1/auth/github/web/callback",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"code": "gh-code", "state": state_tok, "redirect_uri": redirect_uri}
        ).encode(),
    )
    assert cb_status == 200
    issued = json.loads(cb_raw.decode())
    assert issued["github_user"] == "octocat"
    assert issued["token"]

    # Issued token authenticates on Worker A immediately.
    orgs_status, _ = _asgi_call(
        app_a,
        "GET",
        "/v1/orgs",
        headers={"Authorization": f"Bearer {issued['token']}"},
    )
    assert orgs_status == 200

    # Single-use: replaying the same state on either worker fails closed with 400 invalid_state.
    for target_app in (app_a, app_b):
        replay_status, replay_raw = _asgi_call(
            target_app,
            "POST",
            "/v1/auth/github/web/callback",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {"code": "gh-code", "state": state_tok, "redirect_uri": redirect_uri}
            ).encode(),
        )
        assert replay_status == 400
        assert json.loads(replay_raw.decode())["error"] == "invalid_state"

    # Redirect URI mismatch consumes state and rejects with 400 invalid_redirect_uri.
    s2_status, s2_raw = _asgi_call(
        app_a,
        "POST",
        "/v1/auth/github/web/start",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"redirect_uri": redirect_uri}).encode(),
    )
    assert s2_status == 200
    state2 = json.loads(s2_raw.decode())["state"]
    bad_status, bad_raw = _asgi_call(
        app_b,
        "POST",
        "/v1/auth/github/web/callback",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {
                "code": "gh-code",
                "state": state2,
                "redirect_uri": "http://localhost:5174/login/callback",
            }
        ).encode(),
    )
    assert bad_status == 400
    assert json.loads(bad_raw.decode())["error"] == "invalid_redirect_uri"
    after_bad_status, after_bad_raw = _asgi_call(
        app_a,
        "POST",
        "/v1/auth/github/web/callback",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"code": "gh-code", "state": state2, "redirect_uri": redirect_uri}
        ).encode(),
    )
    assert after_bad_status == 400
    assert json.loads(after_bad_raw.decode())["error"] == "invalid_state"

    # TTL cleanup & atomic single-use consume across independent SQLite store handles.
    store_a = SqliteTokenStore(data / "meta.sqlite3")
    store_b = SqliteTokenStore(data / "meta.sqlite3")
    store_a.put_oauth_web_state("expired-state", redirect_uri, ttl_s=60.0, now_ts=1000.0)
    assert store_b.consume_oauth_web_state("expired-state", now_ts=1060.0) is None
    assert store_a.consume_oauth_web_state("expired-state", now_ts=1001.0) is None

    store_a.put_oauth_web_state("race-state", redirect_uri, ttl_s=60.0, now_ts=2000.0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(store_a.consume_oauth_web_state, "race-state", now_ts=2001.0),
            pool.submit(store_b.consume_oauth_web_state, "race-state", now_ts=2001.0),
            pool.submit(store_a.consume_oauth_web_state, "race-state", now_ts=2001.0),
            pool.submit(store_b.consume_oauth_web_state, "race-state", now_ts=2001.0),
        ]
        winners = [f.result(timeout=10) for f in futs if f.result(timeout=10) is not None]
    assert winners == [redirect_uri]


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _wait_health(url: str, *, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=1.0) as resp:  # noqa: S310
                if int(resp.status) == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            time.sleep(0.15)
    raise AssertionError(f"registry did not become healthy: {last}")


@pytest.mark.skipif(
    os.environ.get("AGEVAL_SKIP_UVICORN_WORKERS") == "1",
    reason="operator skipped multi-worker smoke",
)
def test_uvicorn_workers_health_not_starved(tmp_path: Path) -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    port = _free_port()
    data = tmp_path / "reg"
    data.mkdir()
    env = os.environ.copy()
    env["AGEVAL_REGISTRY_FORCE_LOCAL"] = "1"
    env["AGEVAL_REGISTRY_DATA_DIR"] = str(data)
    env["AGEVAL_REGISTRY_BOOTSTRAP_TOKEN"] = "worker-token"
    env["AGEVAL_REGISTRY_WORKERS"] = "2"
    proc = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "services.registry.app",
            "--local",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--data-dir",
            str(data),
            "--bootstrap-token",
            "worker-token",
            "--workers",
            "2",
        ],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_health(url)
        client = RegistryClient(url, token="worker-token")
        client.create_org(name="test", display_name="Test")
        archive, blob_digest, size = build_archive(FIXTURE)
        digest = compute_package_digest(FIXTURE)
        archive_path = tmp_path / "pkg.tar.gz"
        archive_path.write_bytes(archive)

        def _health() -> int:
            return int(client.health()["ok"] is True)

        def _publish() -> int:
            info = client.publish(
                dataset_id="test/publish-min",
                version="0.1.0",
                package_digest=digest,
                blob_digest=blob_digest,
                size=size,
                media_type=MEDIA_TYPE,
                visibility="private",
                archive=archive_path,
                org_id="test",
            )
            return int(info.dataset_id == "test/publish-min")

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_health) for _ in range(8)]
            futs.append(pool.submit(_publish))
            futs.extend(pool.submit(_health) for _ in range(8))
            results = [f.result(timeout=30) for f in as_completed(futs, timeout=40)]
        assert all(results)
        listed = client.list_packages()
        assert any(item.dataset_id == "test/publish-min" for item in listed)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)
