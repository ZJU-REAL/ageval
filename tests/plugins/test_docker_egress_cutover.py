"""egress: llm cutover — prepare online, then the proxy is the only exit.

Logic tests drive DockerHost against a recorded fake docker CLI. The real
boundary is proven by the fidelity test at the bottom, which needs a daemon.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ageval.environments.protocol import BoxSpec, EnvironmentFailure, ExecResult
from ageval.plugins.contrib.docker.host import DockerHost
from ageval.plugins.contrib.docker.transfer import restore_workspace_host_writable

SUBNET = "172.31.0.0/16"
PROXY_IP = "172.31.0.2"


def _spec(tmp_path: Path) -> BoxSpec:
    return BoxSpec(attempt_root=tmp_path / "box", task_root=tmp_path, repo_root=tmp_path)


class _FakeDaemon:
    """Stateful fake: networks and containers carry the facts cutover verifies."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.solver_networks = ["bridge"]
        self.fail: set[str] = set()
        self.timeout_on: set[str] = set()
        self.network: dict[str, Any] = {}
        self.proxy: dict[str, Any] = {}
        self.subnet = SUBNET
        self.proxy_ip = PROXY_IP
        self.solver_name = ""
        self.solver_owner = ""
        self.proxy_name = ""
        self.removed: list[str] = []

    def _ok(self, args: tuple[str, ...], stdout: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    def _solver_row(self) -> dict[str, Any]:
        return {
            "State": {"Running": True},
            "Config": {"Labels": {"ageval.egress.owner": self.solver_owner}},
            "NetworkSettings": {
                "Networks": {name: {"NetworkID": f"id-{name}"} for name in self.solver_networks}
            },
        }

    def __call__(self, *args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        del timeout
        self.calls.append(tuple(args))
        heads = {args[0], " ".join(args[:2])}
        if heads & self.timeout_on:
            raise subprocess.TimeoutExpired(list(args), 1.0)
        if heads & self.fail:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="denied by fake daemon")
        if args[:2] == ("network", "ls"):
            return self._ok(args, "")
        if args[:2] == ("network", "create"):
            name = args[-1]
            if "--subnet" in args:
                self.subnet = args[args.index("--subnet") + 1]
            owner = args[args.index("--label") + 1].split("=", 1)[1]
            self.network = {
                "Id": f"id-{name}",
                "Name": name,
                "Internal": True,
                "EnableIPv6": False,
                "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
                "Labels": {"ageval.egress.owner": owner},
            }
            return self._ok(args, f"id-{name}\n")
        if args[:2] == ("network", "inspect"):
            if not self.network:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="no such network")
            if "{{.Id}}" in args:
                return self._ok(args, f"{self.network['Id']}\n")
            if ".IPAM.Config" in " ".join(args):
                return self._ok(args, f"{self.subnet} \n")
            if "{{json .Labels}}" in args:
                return self._ok(args, json.dumps(self.network["Labels"]))
            return self._ok(args, json.dumps([self.network]))
        if args[:2] == ("network", "rm"):
            self.removed.append(args[-1])
            self.network = {}
            return self._ok(args)
        if args[:1] == ("run",):
            self.solver_name = args[args.index("--name") + 1]
            if "--label" in args:
                self.solver_owner = args[args.index("--label") + 1].split("=", 1)[1]
            return self._ok(args, f"{self.solver_name}\n")
        if args[:1] == ("create",):
            name = args[args.index("--name") + 1]
            self.proxy_name = name
            self.proxy_ip = args[args.index("--ip") + 1]
            owner = args[args.index("--label") + 1].split("=", 1)[1]
            self.proxy = {
                "Name": name,
                "State": {"Running": False},
                "Config": {"Labels": {"ageval.egress.owner": owner}},
                "NetworkSettings": {
                    "Networks": {
                        args[args.index("--network") + 1]: {
                            "NetworkID": f"id-{args[args.index('--network') + 1]}",
                            "IPAddress": args[args.index("--ip") + 1],
                        }
                    }
                },
            }
            return self._ok(args, f"{name}\n")
        if args[:1] == ("start",):
            if self.proxy:
                self.proxy["State"] = {"Running": True}  # type: ignore[index]
            return self._ok(args)
        if args[:1] == ("rm",):
            self.removed.append(args[-1])
            if args[-1] == self.proxy_name:
                self.proxy = {}
            return self._ok(args)
        if args[:1] == ("inspect",):
            target = args[-1]
            if "{{.State.Running}}" in args:
                if target == self.solver_name:
                    return self._ok(args, "true\n")
                running = (self.proxy.get("State") or {}).get("Running", False)
                return self._ok(args, "true\n" if running else "false\n")
            if target == self.solver_name and "-f" not in args:
                return self._ok(args, json.dumps([self._solver_row()]))
            row = self.proxy
            if "{{json .Config.Labels}}" in args:
                if target == self.solver_name:
                    labels = {"ageval.egress.owner": self.solver_owner}
                else:
                    labels = (row.get("Config") or {}).get("Labels") or {}
                return self._ok(args, json.dumps(labels))
            joined = " ".join(args)
            if ").IPAddress" in joined:
                nets = (row.get("NetworkSettings") or {}).get("Networks") or {}
                for name, att in nets.items():
                    if f'"{name}"' in joined:
                        return self._ok(args, f"{att.get('IPAddress', '')}\n")
                return self._ok(args, "")
            if ".NetworkSettings.Networks" in joined:
                return self._ok(args, " ".join(self.solver_networks) + "\n")
            if not row:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="absent")
            return self._ok(args, json.dumps([row]))
        if args[:2] == ("network", "connect"):
            net, target = args[-2], args[-1]
            if target.startswith("ageval-egress-proxy") or target == "proxy":
                nets = self.proxy.setdefault("NetworkSettings", {}).setdefault("Networks", {})  # type: ignore[union-attr]
                nets[net] = {"NetworkID": f"id-{net}", "IPAddress": self.proxy_ip}
            elif target == self.solver_name and net != "bridge":
                self.solver_networks.append(net)
            return self._ok(args)
        if args[:2] == ("network", "disconnect"):
            net, target = args[-2], args[-1]
            if target == self.solver_name and net in self.solver_networks:
                self.solver_networks.remove(net)
            return self._ok(args)
        return self._ok(args)

    def find(self, *prefix: str) -> tuple[str, ...]:
        return next(call for call in self.calls if call[: len(prefix)] == prefix)

    def has(self, *prefix: str) -> bool:
        return any(call[: len(prefix)] == prefix for call in self.calls)


def _patch(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ready: bool = True,
) -> _FakeDaemon:
    fake = _FakeDaemon()
    monkeypatch.setattr("ageval.plugins.contrib.docker.host.docker", fake)
    monkeypatch.setattr(
        "ageval.plugins.contrib.docker.host.resolve_image",
        lambda **_kwargs: ("task:latest", "sha256:abc"),
    )
    monkeypatch.setattr(
        "ageval.plugins.contrib.docker.egress_net.ensure_egress_image",
        lambda **_kwargs: "ageval-egress:test",
    )

    async def fake_probe(self: DockerHost, container: str, argv) -> ExecResult:
        del self, container, argv
        if ready:
            return ExecResult(exit_code=0, stdout="", stderr="")
        return ExecResult(exit_code=1, stdout="", stderr="Network is unreachable")

    monkeypatch.setattr(DockerHost, "_probe_exec", fake_probe)
    return fake


def _host(tmp_path: Path, **options: object) -> DockerHost:
    base: dict[str, object] = {"egress": "llm", "egress_allowlist": ["open.bigmodel.cn"]}
    base.update(options)
    return DockerHost(spec=_spec(tmp_path), options=base)


@pytest.mark.asyncio
async def test_preparation_stays_online_without_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setup must not see a proxy or a host-gateway alias."""
    fake = _patch(monkeypatch)
    host = _host(tmp_path)
    await host.start()
    run = fake.find("run")
    assert run[run.index("--network") + 1] == "bridge"
    assert "--add-host" not in run
    assert host._egress_net.proxy_url is None
    assert not fake.has("network", "create")
    assert host._env_flags({}) == [
        "-e",
        "AGEVAL_WORKSPACE=/attempt/workspace",
        "-e",
        "AGEVAL_ARTIFACTS=/attempt/artifacts",
        "-e",
        "AGEVAL_EVALUATION=/attempt/evaluation",
    ]
    await host.stop(delete=True)


@pytest.mark.asyncio
async def test_restore_workspace_makes_subdirs_host_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run-phase seed writes into setup.sh-owned subdirs, so chmod is recursive."""
    host = _host(tmp_path)
    host._container = "box"
    calls: list[list[str]] = []

    async def rec_exec(argv: Any, **kwargs: Any) -> ExecResult:
        calls.append([str(part) for part in argv])
        return ExecResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(host, "exec", rec_exec)
    await restore_workspace_host_writable(host._exec_for_transfer)
    assert any(c[:2] == ["chmod", "-R"] and "/attempt/workspace" in c for c in calls)
    # Recovery rebuild restores checkpoints into home/.cache, whose files are
    # root-owned after setup.sh; the host process must be able to write them.
    assert any(c[:2] == ["chmod", "-R"] and "/attempt/home" in c for c in calls)
    # chmod alone cannot re-apply a mode to a non-owned file (EPERM), so the
    # home tree is chown'd to the host uid as well.
    assert any(c[0] == "chown" and "-R" in c and "/attempt/home" in c for c in calls)


@pytest.mark.asyncio
async def test_cutover_makes_the_proxy_the_only_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch)
    host = _host(tmp_path)
    await host.start()
    fake.solver_networks = ["bridge"]
    await host.cut_over_egress()

    created = fake.find("network", "create")
    assert "--internal" in created
    assert "--subnet" in created
    assert "--ipv6=false" in created
    assert "com.docker.network.bridge.gateway_mode_ipv4=isolated" in created

    network = created[-1]
    proxy_run = fake.find("create")
    assert proxy_run[proxy_run.index("--ip") + 1] == fake.proxy_ip
    assert proxy_run[proxy_run.index("--network") + 1] == network
    assert "--publish" not in proxy_run and "-p" not in proxy_run
    assert proxy_run[proxy_run.index("--sysctl") + 1] == "net.ipv4.ip_forward=0"
    assert not any("/var/run/docker.sock" in part for part in proxy_run)
    assert not any("ZHIPU" in part or "API_KEY" in part for part in proxy_run)
    assert proxy_run[-4:] == (
        "ageval-egress:test",
        fake.proxy_ip,
        "3128",
        "open.bigmodel.cn",
    )

    # The proxy reaches upstream; the solver keeps only the private attachment.
    assert fake.has("network", "connect", "bridge")
    assert fake.has("network", "connect", network)
    assert fake.has("network", "disconnect", "bridge")
    assert host._egress_net.proxy_url == f"http://{fake.proxy_ip}:3128"

    flags = host._env_flags({})
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert flags[flags.index(f"{name}={host._egress_net.proxy_url}") - 1] == "-e"
    # Only loopback is exempt; every other host must use the proxy.
    for name in ("NO_PROXY", "no_proxy"):
        assert f"{name}=127.0.0.1,localhost,::1" in flags

    handle = host.runtime_handle()
    assert handle["egress_network"] == network
    assert handle["egress_proxy_container"]
    await host.stop(delete=True)
    assert fake.has("network", "rm", network)


@pytest.mark.asyncio
async def test_readiness_failure_fails_closed_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch, ready=False)
    monkeypatch.setattr("ageval.plugins.contrib.docker.egress_net.EGRESS_READY_SECONDS", 0.0)
    host = _host(tmp_path)
    await host.start()
    with pytest.raises(EnvironmentFailure, match="cannot reach the egress proxy"):
        await host.cut_over_egress()
    assert host._egress_net.proxy_url is None
    network = fake.find("network", "create")[-1]
    assert fake.has("network", "rm", network)
    assert host.runtime_handle()["egress_proxy_container"] is None


@pytest.mark.asyncio
async def test_network_create_failure_starts_no_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch)
    fake.fail.add("network create")
    host = _host(tmp_path)
    await host.start()
    with pytest.raises(EnvironmentFailure, match="private egress network"):
        await host.cut_over_egress()
    assert not any(call[:1] == ("run",) and "--ip" in call for call in fake.calls)
    assert host._egress_net.proxy_url is None


@pytest.mark.asyncio
async def test_solver_still_on_bridge_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch)
    host = _host(tmp_path)
    await host.start()

    def keep_bridge(*args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        if args[:2] == ("network", "disconnect"):
            fake.calls.append(tuple(args))
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return fake(*args, timeout=timeout)

    monkeypatch.setattr("ageval.plugins.contrib.docker.host.docker", keep_bridge)
    with pytest.raises(EnvironmentFailure, match="networks after cutover"):
        await host.cut_over_egress()
    assert host._egress_net.proxy_url is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"network": "none"}, "default bridge"),
        ({"network": "host"}, "default bridge"),
        ({"network_mode": "service:api"}, "network_mode"),
    ],
)
async def test_unsupported_network_overrides_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, object], message: str
) -> None:
    _patch(monkeypatch)
    host = _host(tmp_path, **options)
    with pytest.raises(EnvironmentFailure, match=message):
        await host.start()


@pytest.mark.asyncio
async def test_compose_sidecar_network_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch)
    host = _host(tmp_path)
    with pytest.raises(EnvironmentFailure, match="compose sidecar network"):
        host._egress_net.reject_unsupported(
            network="bridge",
            network_mode_set=False,
            on_compose_network=True,
            service=None,
        )


@pytest.mark.asyncio
async def test_without_egress_the_cutover_is_a_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch)
    host = DockerHost(spec=_spec(tmp_path), options={"network": "none"})
    await host.start()
    await host.cut_over_egress()
    assert not fake.has("network", "create")
    assert host._egress_net.proxy_url is None
    assert host.runtime_handle()["egress_network"] is None
    await host.stop(delete=True)


# --- sidecar create/start failures must not leak a named container -----------


@pytest.mark.asyncio
async def test_sidecar_start_failure_removes_the_created_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`create` succeeded, `start` failed: the box exists and must be reclaimed."""
    fake = _patch(monkeypatch)
    fake.fail.add("start")
    host = _host(tmp_path)
    await host.start()
    with pytest.raises(EnvironmentFailure, match="egress proxy start failed"):
        await host.cut_over_egress()
    created = fake.find("create")
    name = created[created.index("--name") + 1]
    assert name in fake.removed, f"created sidecar {name} leaked"
    assert fake.has("network", "rm", fake.find("network", "create")[-1])
    assert host._egress_net.proxy_url is None
    assert host.runtime_handle()["egress_proxy_container"] is None


@pytest.mark.asyncio
async def test_sidecar_create_timeout_still_cleans_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timed-out create may have made the container; teardown knows its name."""
    fake = _patch(monkeypatch)
    fake.timeout_on.add("create")
    host = _host(tmp_path)
    await host.start()
    with pytest.raises(subprocess.TimeoutExpired):
        await host.cut_over_egress()
    assert host._egress_net.proxy is None
    # The name was registered before the call, so cleanup addressed it.
    assert any(call[:2] == ("rm", "-f") for call in fake.calls)
    assert fake.has("network", "rm")
    assert host._egress_net.proxy_url is None


@pytest.mark.asyncio
async def test_network_create_timeout_cleans_the_registered_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _patch(monkeypatch)
    fake.timeout_on.add("network create")
    host = _host(tmp_path)
    await host.start()
    with pytest.raises(subprocess.TimeoutExpired):
        await host.cut_over_egress()
    assert fake.has("network", "rm")
    assert host._egress_net.network is None
    assert host._egress_net.proxy_url is None


# --- recovery: a recorded handle is evidence only after it is verified -------


async def _cut_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake = _patch(monkeypatch)
    host = _host(tmp_path)
    await host.start()
    await host.cut_over_egress()
    handle = dict(host.runtime_handle())
    # Model the recorded resources under the names a later host will look up.
    fake.proxy["Name"] = handle["egress_proxy_container"]
    return fake, host, handle


def _resuming(tmp_path: Path) -> DockerHost:
    return _host(tmp_path)


@pytest.mark.asyncio
async def test_reattach_adopts_a_verified_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, host, handle = await _cut_over(tmp_path, monkeypatch)
    fake.proxy["NetworkSettings"]["Networks"]["bridge"] = {"NetworkID": "id-bridge"}
    resumed = _resuming(tmp_path)
    await resumed.attach(handle)
    assert resumed.reattached is True
    assert resumed._egress_net.proxy_url == host._egress_net.proxy_url
    assert resumed._egress_net.network_id == handle["egress_network_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        ({"Internal": False}, "not internal"),
        ({"EnableIPv6": True}, "not IPv4-only"),
        ({"Options": {}}, "gateway is not isolated"),
        ({"Labels": {"ageval.egress.owner": "someone-else"}}, "not owned by this attempt"),
        ({"Name": "bridge"}, "id and name disagree"),
    ],
)
async def test_reattach_refuses_a_weakened_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutate: dict[str, object], message: str
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.network.update(mutate)
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match=message):
        await resumed.attach(handle)
    assert resumed._egress_net.proxy_url is None
    # Unverified resources must never become ours to delete.
    assert resumed._egress_net.network is None
    assert resumed._egress_net.proxy is None


@pytest.mark.asyncio
async def test_reattach_refuses_a_handle_pointing_at_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    handle["egress_network"] = "bridge"
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="id and name disagree"):
        await resumed.attach(handle)
    assert resumed._egress_net.network is None


@pytest.mark.asyncio
async def test_reattach_refuses_a_foreign_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.proxy["Config"]["Labels"] = {"ageval.egress.owner": "someone-else"}
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="proxy is not owned by this attempt"):
        await resumed.attach(handle)
    assert resumed._egress_net.proxy is None


@pytest.mark.asyncio
async def test_reattach_refuses_a_proxy_on_an_external_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.proxy["NetworkSettings"]["Networks"]["some-other-net"] = {"NetworkID": "x"}
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="unexpected networks"):
        await resumed.attach(handle)
    assert resumed._egress_net.proxy is None


@pytest.mark.asyncio
async def test_reattach_refuses_a_stopped_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.proxy["State"] = {"Running": False}
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="proxy is not running"):
        await resumed.attach(handle)
    assert resumed._egress_net.proxy is None


@pytest.mark.asyncio
@pytest.mark.parametrize("drop", ["egress_network_id", "egress_owner", "egress_proxy_container"])
async def test_reattach_refuses_an_incomplete_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop: str
) -> None:
    _fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    handle.pop(drop)
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="no complete egress identity"):
        await resumed.attach(handle)
    assert resumed._egress_net.network is None


@pytest.mark.asyncio
async def test_reattach_refuses_an_unexpected_solver_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.solver_networks = ["bridge"]
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="recorded solver networks"):
        await resumed.attach(handle)
    assert resumed._egress_net.proxy_url is None
    assert resumed._container is None
    assert resumed._egress_net.network is None
    assert resumed._egress_net.proxy is None


# --- discard only reclaims what carries our ownership token ------------------


@pytest.mark.asyncio
async def test_discard_removes_owned_proxy_and_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fresh = _resuming(tmp_path)
    await fresh.discard(handle)
    assert fake.has("rm", "-f", str(handle["egress_proxy_container"]))
    assert fake.has("network", "rm", str(handle["egress_network"]))


@pytest.mark.asyncio
async def test_discard_leaves_foreign_resources_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _host_obj, handle = await _cut_over(tmp_path, monkeypatch)
    fake.network["Labels"] = {"ageval.egress.owner": "someone-else"}
    fake.proxy["Config"]["Labels"] = {"ageval.egress.owner": "someone-else"}
    fresh = _resuming(tmp_path)
    await fresh.discard(handle)
    assert not fake.has("network", "rm", str(handle["egress_network"]))
    assert not fake.has("rm", "-f", str(handle["egress_proxy_container"]))


def test_cutover_chain_is_a_bound_default_not_opt_in() -> None:
    """`environment: docker` alone must bind the boundary.

    Chain resolution keeps only default and explicitly-listed rows, so an
    opt-in security chain disappears for a job that never names this plugin.
    """
    from ageval.plugins.builtin import load_builtin_environments
    from ageval.plugins.registry import ExtensionRegistry
    from ageval.plugins.slots import AFTER_ENVIRONMENT

    registry = ExtensionRegistry()
    load_builtin_environments(registry)
    row = registry.get_registration(AFTER_ENVIRONMENT, "docker")
    assert row is not None and row.is_default is True


def test_cutover_chain_survives_resolution_without_explicit_docker() -> None:
    from ageval.plugins.builtin import load_builtin_environments
    from ageval.plugins.defaults import register_defaults
    from ageval.plugins.protocol import BindingIntent
    from ageval.plugins.registry import ExtensionRegistry
    from ageval.plugins.resolve import resolve
    from ageval.plugins.slots import AFTER_ENVIRONMENT, ENVIRONMENT

    registry = ExtensionRegistry()
    register_defaults(registry)
    load_builtin_environments(registry)
    graph = resolve(
        BindingIntent(profile_id="solver", environment="docker"),
        registry,
        materialize=False,
    )
    chain = graph.chains.get(AFTER_ENVIRONMENT) or []
    assert [ref.plugin_id for ref in chain] == ["docker"]
    assert graph.services[ENVIRONMENT] == "docker"


# --- A/B mixed handles: a refused recovery must not adopt or delete B ---------


def _two_attempt_fake(monkeypatch: pytest.MonkeyPatch) -> _FakeDaemon:
    """B owns a valid private network + sidecar; A owns a different solver."""
    fake = _patch(monkeypatch)
    fake.network = {
        "Id": "id-net-B",
        "Name": "net-B",
        "Internal": True,
        "EnableIPv6": False,
        "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
        "Labels": {"ageval.egress.owner": "owner-B"},
    }
    fake.proxy_name = "proxy-B"
    fake.proxy = {
        "Name": "proxy-B",
        "State": {"Running": True},
        "Config": {"Labels": {"ageval.egress.owner": "owner-B"}},
        "NetworkSettings": {
            "Networks": {
                "net-B": {"NetworkID": "id-net-B", "IPAddress": PROXY_IP},
                "bridge": {"NetworkID": "id-bridge"},
            }
        },
    }
    fake.solver_name = "solver-A"
    fake.solver_owner = "owner-A"
    fake.solver_networks = ["net-B"]
    return fake


def _mixed_handle() -> dict[str, object]:
    """A's solver paired with B's network, sidecar and owner."""
    return {
        "container_id": "solver-A",
        "egress_network": "net-B",
        "egress_network_id": "id-net-B",
        "egress_proxy_container": "proxy-B",
        "egress_owner": "owner-B",
    }


@pytest.mark.asyncio
async def test_mixed_handle_refused_and_stop_discard_leave_b_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _two_attempt_fake(monkeypatch)
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="solver is not owned by this attempt"):
        await resumed.attach(_mixed_handle())
    # Nothing was adopted, so the refusing host has no cleanup reference.
    assert resumed._container is None
    assert resumed._egress_net.network is None
    assert resumed._egress_net.proxy is None
    assert resumed._egress_net.proxy_url is None

    await resumed.stop(delete=True)
    await resumed.discard(_mixed_handle())
    # B's sidecar and network must survive both calls.
    assert "proxy-B" not in fake.removed
    assert "net-B" not in fake.removed
    assert fake.network and fake.proxy


@pytest.mark.asyncio
async def test_membership_failure_refused_and_stop_discard_leave_b_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _two_attempt_fake(monkeypatch)
    # A's solver carries B's owner but sits on the ordinary bridge, not B's net.
    fake.solver_owner = "owner-B"
    fake.solver_networks = ["bridge"]
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="recorded solver networks"):
        await resumed.attach(_mixed_handle())
    assert resumed._container is None
    assert resumed._egress_net.proxy is None

    await resumed.stop(delete=True)
    # A subsequent mixed discard (foreign solver) must still leave B alone.
    fake.solver_owner = "owner-A"
    await resumed.discard(_mixed_handle())
    assert "proxy-B" not in fake.removed
    assert "net-B" not in fake.removed
    assert fake.network and fake.proxy


@pytest.mark.asyncio
async def test_readiness_failure_refused_and_stop_leaves_b_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _two_attempt_fake(monkeypatch)
    # Make the handle internally consistent (all B) so verification reaches readiness.
    fake.solver_owner = "owner-B"
    handle = _mixed_handle()
    handle["egress_owner"] = "owner-B"

    async def not_ready(self: DockerHost, container: str, argv) -> ExecResult:
        del self, container, argv
        return ExecResult(exit_code=1, stdout="", stderr="Network is unreachable")

    monkeypatch.setattr(DockerHost, "_probe_exec", not_ready)
    monkeypatch.setattr("ageval.plugins.contrib.docker.egress_net.EGRESS_READY_SECONDS", 0.0)
    resumed = _resuming(tmp_path)
    with pytest.raises(EnvironmentFailure, match="cannot reach the egress proxy"):
        await resumed.attach(handle)
    # Readiness failed before adoption: no cleanup reference to B exists.
    assert resumed._container is None
    assert resumed._egress_net.network is None
    assert resumed._egress_net.proxy is None
    assert resumed._egress_net.proxy_url is None

    await resumed.stop(delete=True)
    assert "proxy-B" not in fake.removed
    assert "net-B" not in fake.removed
    # A mixed discard after the refused recovery must also leave B alone.
    fake.solver_owner = "owner-A"
    await resumed.discard(_mixed_handle())
    assert "proxy-B" not in fake.removed
    assert "net-B" not in fake.removed
    assert fake.network and fake.proxy


@pytest.mark.asyncio
async def test_egress_compose_internal_mcp_reachable_and_external_not_auto_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from ageval.application.attempt_runtime import egress_allowlist, mcp_compose_hosts
    from ageval.config.model import freeze

    fake = _patch(monkeypatch)
    host = _host(tmp_path, egress_mcp_compose_hosts=["mcp-sidecar"])
    await host.start()
    fake.solver_networks = ["proj_default"]
    await host._egress_net.cut_over(
        str(host._container),
        probe_exec=host._probe_exec,
        compose_network="proj_default",
        compose_sidecars=[("mcp-sidecar", "cid-mcp-sidecar")],
    )
    # Sidecar joined internal network with its compose alias; solver left proj_default.
    assert any(call[:4] == ("network", "connect", "--alias", "mcp-sidecar") for call in fake.calls)
    assert fake.has("network", "disconnect", "proj_default")
    flags = host._env_flags({})
    assert "NO_PROXY=127.0.0.1,localhost,::1,mcp-sidecar" in flags
    assert "no_proxy=127.0.0.1,localhost,::1,mcp-sidecar" in flags

    # Teardown disconnects sidecar before removing the private network.
    await host.stop(delete=True)
    assert any(
        call[:3] == ("network", "disconnect", "-f") and "cid-mcp-sidecar" in call
        for call in fake.calls
    )

    # External MCP URLs are NOT auto-added to egress_allowlist; compose hosts are extracted.
    lock = SimpleNamespace(
        agent_profiles=(freeze({"id": "s", "base_url": "https://api.openai.com/v1"}),),
        job_overlay=freeze({"environment": "docker", "agent_profiles": {}}),
        mcp_servers=(
            freeze({"name": "local", "transport": "http", "url": "http://mcp-sidecar:8080/mcp"}),
            freeze(
                {"name": "ext", "transport": "http", "url": "https://external-mcp.example.com/mcp"}
            ),
        ),
    )
    assert mcp_compose_hosts(lock) == ["mcp-sidecar"]  # type: ignore[arg-type]
    allow = egress_allowlist(lock)  # type: ignore[arg-type]
    assert "api.openai.com" in allow
    assert "external-mcp.example.com" not in allow
