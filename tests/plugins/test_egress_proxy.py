"""egress: llm proxy allowlists bound hosts and refuses the rest."""

from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from ageval.plugins.contrib.docker.egress import (
    CONNECT_TIMEOUT_SECONDS,
    IDLE_TIMEOUT_SECONDS,
    AllowlistProxy,
)


def test_proxy_allows_listed_host_and_forbids_others() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            del format, args

    origin = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=origin.serve_forever, daemon=True).start()
    origin_port = int(origin.server_address[1])
    proxy = AllowlistProxy(["127.0.0.1"])
    try:
        proxy.start()
        proxy_url = f"http://127.0.0.1:{proxy.port}"
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        with opener.open(f"http://127.0.0.1:{origin_port}/", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == b"ok"
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            opener.open("http://example.com/", timeout=5)
        assert forbidden.value.code == 403
    finally:
        proxy.stop()
        origin.shutdown()


def test_empty_allowlist_refuses_to_start() -> None:
    proxy = AllowlistProxy([])
    with pytest.raises(RuntimeError, match="base_url"):
        proxy.start()


def test_docker_host_llm_egress_without_hosts_fails_closed(tmp_path: Path) -> None:
    from ageval.environments.protocol import BoxSpec, EnvironmentFailure
    from ageval.plugins.contrib.docker.host import DockerHost

    host = DockerHost(
        spec=BoxSpec(attempt_root=tmp_path / "box", task_root=tmp_path, repo_root=tmp_path),
        options={"egress": "llm", "egress_allowlist": []},
    )
    with pytest.raises(EnvironmentFailure, match="base_url"):
        host._egress_net.reject_unsupported(
            network="bridge",
            network_mode_set=False,
            on_compose_network=False,
            service=None,
        )


def test_proxy_binds_only_the_address_it_is_given() -> None:
    """The sidecar must not serve the ordinary bridge it also sits on."""
    proxy = AllowlistProxy(["open.bigmodel.cn"], bind_host="127.0.0.1", port=0)
    proxy.start()
    try:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5):
            pass
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip != "127.0.0.1":
            with pytest.raises(OSError), socket.create_connection((host_ip, proxy.port), timeout=5):
                pass
    finally:
        proxy.stop()


def _start_delayed_echo_server(delay_sec: float) -> tuple[socket.socket, int, threading.Event]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)
    stop = threading.Event()
    port = int(srv.getsockname()[1])

    def _handle(conn: socket.socket) -> None:
        try:
            conn.settimeout(2.0)
            req = conn.recv(4096)
            if not req:
                return
            if stop.wait(delay_sec):
                return
            conn.sendall(b"echo:" + req)
        except OSError:
            pass
        finally:
            conn.close()

    def _accept() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=_handle, args=(conn,), daemon=True).start()

    threading.Thread(target=_accept, daemon=True).start()
    return srv, port, stop


def test_connect_tunnel_survives_slow_ttfb_past_connect_timeout() -> None:
    assert CONNECT_TIMEOUT_SECONDS == 30.0
    assert IDLE_TIMEOUT_SECONDS == 600.0
    default_proxy = AllowlistProxy(["127.0.0.1"])
    assert default_proxy.connect_timeout == 30.0
    assert default_proxy.idle_timeout == 600.0

    srv, origin_port, stop = _start_delayed_echo_server(delay_sec=0.6)
    proxy = AllowlistProxy(
        ["127.0.0.1"],
        connect_timeout=0.25,
        idle_timeout=3.0,
    )
    try:
        proxy.start()
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0) as client:
            client.sendall(
                f"CONNECT 127.0.0.1:{origin_port} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{origin_port}\r\n\r\n".encode("ascii")
            )
            established = b""
            while b"\r\n\r\n" not in established:
                chunk = client.recv(4096)
                assert chunk
                established += chunk
            assert established.startswith(b"HTTP/1.1 200 ")
            client.sendall(b"slow-reasoning\n")
            reply = client.recv(4096)
            assert reply == b"echo:slow-reasoning\n"
    finally:
        stop.set()
        proxy.stop()
        srv.close()


def test_connect_tunnel_closes_after_idle_timeout() -> None:
    srv, origin_port, stop = _start_delayed_echo_server(delay_sec=2.0)
    proxy = AllowlistProxy(
        ["127.0.0.1"],
        connect_timeout=0.5,
        idle_timeout=0.2,
    )
    try:
        proxy.start()
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0) as client:
            client.settimeout(2.0)
            client.sendall(
                f"CONNECT 127.0.0.1:{origin_port} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{origin_port}\r\n\r\n".encode("ascii")
            )
            established = b""
            while b"\r\n\r\n" not in established:
                chunk = client.recv(4096)
                assert chunk
                established += chunk
            assert established.startswith(b"HTTP/1.1 200 ")
            client.sendall(b"stalled\n")
            assert client.recv(4096) == b""
    finally:
        stop.set()
        proxy.stop()
        srv.close()
