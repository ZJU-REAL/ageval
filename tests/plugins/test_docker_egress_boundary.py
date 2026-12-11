"""Real Docker: after cutover the proxy is the solver's only exit.

No model credential and no external host is needed. A controlled origin
container stands in for an allowlisted destination, so the boundary is observed
as a network fact rather than inferred from a proxy status code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ageval.environments.protocol import BoxSpec, EnvironmentFailure
from ageval.plugins.contrib.docker.host import DockerHost
from ageval.plugins.contrib.docker.images import daemon_available, docker

_ORIGIN_SCRIPT = (
    "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        b = b'origin-ok'\n"
    "        self.send_response(200)\n"
    "        self.send_header('Content-Length', str(len(b)))\n"
    "        self.end_headers()\n"
    "        self.wfile.write(b)\n"
    "    def log_message(self, *a):\n"
    "        pass\n"
    "ThreadingHTTPServer(('0.0.0.0', 8010), H).serve_forever()\n"
)

_CLEAR_PROXY = [
    "env",
    "-u",
    "HTTP_PROXY",
    "-u",
    "HTTPS_PROXY",
    "-u",
    "http_proxy",
    "-u",
    "https_proxy",
    "-u",
    "NO_PROXY",
    "-u",
    "no_proxy",
    "-u",
    "ALL_PROXY",
    "-u",
    "all_proxy",
]


def _skip_reason() -> str:
    if os.environ.get("AGEVAL_SKIP_DOCKER") == "1":
        return "AGEVAL_SKIP_DOCKER=1"
    if not daemon_available():
        return "docker daemon is not available"
    return ""


_SKIP = _skip_reason()
pytestmark = pytest.mark.skipif(bool(_SKIP), reason=_SKIP or "docker")


@pytest.mark.asyncio
async def test_cutover_leaves_no_direct_route(tmp_path: Path) -> None:
    """Setup reaches the origin; after cutover only the proxy answers for it."""
    origin = docker(
        "run",
        "-d",
        "--network",
        "bridge",
        "python:3.12-slim",
        "python3",
        "-c",
        _ORIGIN_SCRIPT,
    )
    assert origin.returncode == 0, origin.stderr
    origin_id = origin.stdout.strip()
    origin_ip = docker(
        "inspect", "-f", "{{.NetworkSettings.Networks.bridge.IPAddress}}", origin_id
    ).stdout.strip()
    assert origin_ip

    host = DockerHost(
        spec=BoxSpec(attempt_root=tmp_path / "box", task_root=tmp_path, repo_root=tmp_path),
        options={
            "image": "python:3.12-slim",
            "egress": "llm",
            "egress_allowlist": [origin_ip],
        },
    )
    await host.preflight()
    await host.start()
    handle = host.runtime_handle()
    cid = str(handle["container_id"])
    try:
        # Preparation: ordinary bridge, no proxy variables, origin reachable.
        assert host._egress_net.proxy_url is None
        prep = await host.exec(
            ["python3", "-c", "import os;print(any('proxy' in k.lower() for k in os.environ))"],
            timeout_sec=60,
        )
        assert prep.stdout.strip() == "False"
        reached = await host.exec(
            [
                "python3",
                "-c",
                f"import socket;socket.create_connection(('{origin_ip}',8010),timeout=10).close();"
                "print('ok')",
            ],
            timeout_sec=60,
        )
        assert reached.exit_code == 0, reached.stderr

        await host.cut_over_egress()
        assert host._egress_net.proxy_url is not None
        handle = host.runtime_handle()

        networks = docker(
            "inspect",
            "-f",
            "{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}",
            cid,
        )
        assert networks.stdout.split() == [handle["egress_network"]]

        # Direct TCP with every proxy variable cleared, in the solver namespace.
        direct_script = (
            "import json,socket\n"
            "out={}\n"
            "try:\n"
            f"    socket.create_connection(('{origin_ip}',8010),timeout=6).close()\n"
            "    out['origin']='REACHABLE'\n"
            "except OSError as exc:\n"
            "    out['origin']=f'blocked:{exc.errno}'\n"
            "lines=open('/proc/net/route').read().splitlines()[1:]\n"
            "out['default_route']=any(l.split()[1]=='00000000' for l in lines)\n"
            "print(json.dumps(out))\n"
        )
        direct = await host.exec([*_CLEAR_PROXY, "python3", "-c", direct_script], timeout_sec=90)
        assert direct.exit_code == 0, direct.stderr
        facts = json.loads(direct.stdout)
        assert facts["origin"].startswith("blocked:"), facts
        assert facts["default_route"] is False

        # Through the proxy the same allowlisted origin still answers.
        via = await host.exec(
            [
                "python3",
                "-c",
                "import os,urllib.request\n"
                "u=os.environ['HTTP_PROXY']\n"
                "op=urllib.request.build_opener(urllib.request.ProxyHandler({'http':u}))\n"
                f"print(op.open('http://{origin_ip}:8010/',timeout=25).read().decode())",
            ],
            timeout_sec=90,
        )
        assert via.exit_code == 0, via.stderr
        assert via.stdout.strip() == "origin-ok"

        # An entry's own in-box service stays reachable: loopback is exempt,
        # because it never leaves the box and so cannot bypass the allowlist.
        loopback = await host.exec(
            [
                "python3",
                "-c",
                "import threading,urllib.request\n"
                "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
                "class H(BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n"
                "        self.send_response(200);self.send_header('Content-Length','2')\n"
                "        self.end_headers();self.wfile.write(b'hi')\n"
                "    def log_message(self,*a):\n"
                "        pass\n"
                "s=HTTPServer(('127.0.0.1',8765),H)\n"
                "threading.Thread(target=s.serve_forever,daemon=True).start()\n"
                "print(urllib.request.urlopen('http://127.0.0.1:8765/',timeout=15).read().decode())\n"
                "s.shutdown()",
            ],
            timeout_sec=90,
        )
        assert loopback.exit_code == 0, loopback.stderr
        assert loopback.stdout.strip() == "hi"

        # A fresh host adopts the box only after rechecking the same boundary.
        resumed = DockerHost(
            spec=BoxSpec(attempt_root=tmp_path / "box", task_root=tmp_path, repo_root=tmp_path),
            options={
                "image": "python:3.12-slim",
                "egress": "llm",
                "egress_allowlist": [origin_ip],
            },
        )
        await resumed.attach(handle)
        assert resumed.reattached is True
        assert resumed._egress_net.proxy_url == host._egress_net.proxy_url
        assert resumed._egress_net.network == handle["egress_network"]

        # Killing the sidecar makes the recorded handle unadoptable.
        docker("stop", str(handle["egress_proxy_container"]), timeout=120.0)
        weaker = DockerHost(
            spec=BoxSpec(attempt_root=tmp_path / "box", task_root=tmp_path, repo_root=tmp_path),
            options={
                "image": "python:3.12-slim",
                "egress": "llm",
                "egress_allowlist": [origin_ip],
            },
        )
        with pytest.raises(EnvironmentFailure, match="proxy is not running"):
            await weaker.attach(handle)
        assert weaker._egress_net.proxy_url is None
        docker("start", str(handle["egress_proxy_container"]), timeout=120.0)

        # A host that is not allowlisted is refused by the proxy itself.
        denied = await host.exec(
            [
                "python3",
                "-c",
                "import os,urllib.request,urllib.error\n"
                "u=os.environ['HTTP_PROXY']\n"
                "op=urllib.request.build_opener(urllib.request.ProxyHandler({'http':u}))\n"
                "try:\n"
                "    op.open('http://example.invalid/',timeout=25)\n"
                "    print('allowed')\n"
                "except urllib.error.HTTPError as exc:\n"
                "    print(exc.code)",
            ],
            timeout_sec=90,
        )
        assert denied.stdout.strip() == "403", denied.stdout + denied.stderr
    finally:
        await host.stop(delete=True)
        docker("rm", "-f", origin_id, timeout=120.0)

    assert docker("inspect", cid).returncode != 0
    assert docker("inspect", str(handle["egress_proxy_container"])).returncode != 0
    assert docker("network", "inspect", str(handle["egress_network"])).returncode != 0


@pytest.mark.asyncio
async def test_mixed_handle_recovery_never_deletes_the_other_attempt(tmp_path: Path) -> None:
    """Real daemon: A's solver + B's network/proxy is refused, and B survives.

    Two independent cut-over Attempts are created as our own fixtures. A handle
    mixing A's solver with B's restriction must be refused without adopting
    anything, and neither stop nor a mixed discard may delete B's resources.
    """
    options = {
        "image": "python:3.12-slim",
        "egress": "llm",
        "egress_allowlist": ["open.bigmodel.cn"],
    }
    host_a = DockerHost(
        spec=BoxSpec(attempt_root=tmp_path / "a", task_root=tmp_path, repo_root=tmp_path),
        options=options,
    )
    host_b = DockerHost(
        spec=BoxSpec(attempt_root=tmp_path / "b", task_root=tmp_path, repo_root=tmp_path),
        options=options,
    )
    await host_a.preflight()
    await host_b.preflight()
    await host_a.start()
    await host_b.start()
    try:
        await host_a.cut_over_egress()
        await host_b.cut_over_egress()
        handle_a = host_a.runtime_handle()
        handle_b = host_b.runtime_handle()
        assert handle_a["egress_owner"] != handle_b["egress_owner"]

        mixed = {
            "container_id": handle_a["container_id"],
            "egress_network": handle_b["egress_network"],
            "egress_network_id": handle_b["egress_network_id"],
            "egress_proxy_container": handle_b["egress_proxy_container"],
            "egress_owner": handle_b["egress_owner"],
        }
        resumed = DockerHost(
            spec=BoxSpec(attempt_root=tmp_path / "r", task_root=tmp_path, repo_root=tmp_path),
            options=options,
        )
        with pytest.raises(EnvironmentFailure, match="solver is not owned by this attempt"):
            await resumed.attach(mixed)
        assert resumed._container is None
        assert resumed._egress_net.network is None
        assert resumed._egress_net.proxy is None
        assert resumed._egress_net.proxy_url is None

        # Neither cleanup path on the refusing host may touch B.
        await resumed.stop(delete=True)
        await resumed.discard(mixed)
        assert docker("inspect", str(handle_b["egress_proxy_container"])).returncode == 0
        assert docker("network", "inspect", str(handle_b["egress_network"])).returncode == 0
        # A's solver is also untouched by the mixed discard.
        assert docker("inspect", str(handle_a["container_id"])).returncode == 0
    finally:
        await host_a.stop(delete=True)
        await host_b.stop(delete=True)
