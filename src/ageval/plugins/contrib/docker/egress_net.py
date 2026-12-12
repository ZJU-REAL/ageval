"""Model-only egress (``egress: llm``): private internal network, proxy wiring & cleanup.

During environment setup, the solver container sits on the ordinary bridge.
At ``after_environment`` cutover, this module creates an isolated IPv4-only
``--internal`` bridge network, starts the allowlist proxy sidecar bound to a
static address on that network, moves the solver onto it, disconnects the
bridge, and probes reachability from inside the solver namespace. Failure
tears down every resource created so the solver never runs with a proxy URL on
a network that can route around it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from ageval.environments.protocol import EnvironmentFailure, ExecResult
from ageval.plugins.contrib.docker.compose import DockerCli
from ageval.plugins.contrib.docker.egress import PROXY_PORT
from ageval.plugins.contrib.docker.images import docker, ensure_egress_image

EGRESS_READY_SECONDS = 60.0
LOOPBACK_NO_PROXY = "127.0.0.1,localhost,::1"
EGRESS_OWNER_LABEL = "ageval.egress.owner"
_NETWORKS_FORMAT = "{{range $name, $net := .NetworkSettings.Networks}}{{$name}} {{end}}"


class ProbeExecFn(Protocol):
    """Run one short command inside an explicit container without adopting it."""

    async def __call__(self, container: str, argv: Sequence[str]) -> ExecResult: ...


@dataclass(frozen=True, slots=True)
class EgressIdentity:
    """Verified egress network + sidecar facts ready to adopt on resume."""

    network: str
    network_id: str
    proxy: str
    owner: str
    proxy_url: str


def parse_allowlist(raw: object) -> tuple[str, ...]:
    """Normalize ``egress_allowlist`` option into a tuple of non-empty hostnames."""
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw if str(item).strip())
    return ()


def proxy_env_vars(
    proxy_url: str | None,
    *,
    extra_no_proxy: Sequence[str] = (),
) -> dict[str, str]:
    """Container environment variables routing HTTP(S) traffic through the proxy."""
    if not proxy_url:
        return {}
    no_proxy_items = [LOOPBACK_NO_PROXY]
    for item in extra_no_proxy:
        cleaned = str(item).strip()
        if cleaned and cleaned not in no_proxy_items:
            no_proxy_items.append(cleaned)
    no_proxy = ",".join(no_proxy_items)
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        # Loopback and declared compose-internal MCP endpoints stay exempt;
        # external destinations still have to pass through the allowlist proxy.
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
        # Node's fetch (undici) ignores HTTP_PROXY unless this is set; pi and
        # opencode are Node entries, so without it they dial the gateway
        # directly and hang on the isolated network.
        "NODE_USE_ENV_PROXY": "1",
    }


def existing_ipv4_subnets(docker_cli: DockerCli = docker) -> list[ipaddress.IPv4Network]:
    """List IPv4 subnets currently allocated across local Docker networks."""
    listed = docker_cli("network", "ls", "-q", timeout=60.0)
    ids = (listed.stdout or "").split()
    if listed.returncode != 0 or not ids:
        return []
    found = docker_cli(
        "network",
        "inspect",
        "-f",
        "{{range .IPAM.Config}}{{.Subnet}} {{end}}",
        *ids,
        timeout=60.0,
    )
    if found.returncode != 0:
        return []
    out: list[ipaddress.IPv4Network] = []
    for token in (found.stdout or "").split():
        if ":" in token:
            continue
        try:
            out.append(ipaddress.IPv4Network(token, strict=False))
        except ValueError:
            continue
    return out


def pick_egress_subnet(
    docker_cli: DockerCli = docker,
    *,
    prefixlen: int = 29,
) -> ipaddress.IPv4Network:
    """Allocate a free private subnet for the proxy's static ``--ip``.

    Docker rejects a static address on an auto-IPAM network, so the private
    egress bridge must be created with an explicit subnet that does not overlap
    any existing Docker network.
    """
    existing = existing_ipv4_subnets(docker_cli)
    for _ in range(64):
        octets = uuid.uuid4().bytes[:2]
        candidate = ipaddress.IPv4Network(f"10.{octets[0]}.{octets[1]}.0/{prefixlen}")
        if not any(candidate.overlaps(net) for net in existing):
            return candidate
    raise EnvironmentFailure(
        "environment_egress_failed",
        "could not allocate a free private egress subnet",
    )


def network_id_of(name: str, docker_cli: DockerCli = docker) -> str:
    """Return the daemon's own id for a network we just created."""
    found = docker_cli("network", "inspect", "-f", "{{.Id}}", name, timeout=60.0)
    network_id = (found.stdout or "").strip()
    if found.returncode != 0 or not network_id:
        raise EnvironmentFailure(
            "environment_egress_failed",
            f"private egress network {name} has no daemon id",
        )
    return network_id


def owned_by(
    target: str,
    owner: str,
    *,
    container: bool,
    docker_cli: DockerCli = docker,
) -> bool:
    """True only when this resource carries the attempt's ownership label."""
    fmt = "{{json .Config.Labels}}" if container else "{{json .Labels}}"
    found = docker_cli(
        *(("inspect",) if container else ("network", "inspect")),
        "-f",
        fmt,
        target,
        timeout=60.0,
    )
    if found.returncode != 0:
        return False
    try:
        labels = json.loads(found.stdout or "{}")
    except json.JSONDecodeError:
        return False
    return isinstance(labels, dict) and labels.get(EGRESS_OWNER_LABEL) == owner


def is_solver_owned(
    container_id: str,
    owner: str,
    *,
    docker_cli: DockerCli = docker,
) -> bool:
    """True when no egress owner is claimed or the container carries *owner*."""
    return not owner or (
        bool(container_id) and owned_by(container_id, owner, container=True, docker_cli=docker_cli)
    )


def discard_owned_egress(
    handle: Mapping[str, object],
    *,
    docker_cli: DockerCli = docker,
) -> None:
    """Remove recorded egress proxy and private network only if owned by the handle."""
    owner = str(handle.get("egress_owner") or "").strip()
    if not owner:
        return
    proxy = str(handle.get("egress_proxy_container") or "").strip()
    network = str(handle.get("egress_network") or "").strip()
    if proxy and owned_by(proxy, owner, container=True, docker_cli=docker_cli):
        docker_cli("rm", "-f", proxy, timeout=120.0)
    if network and owned_by(network, owner, container=False, docker_cli=docker_cli):
        docker_cli("network", "rm", network, timeout=120.0)


def _inspect_first_row(stdout: str) -> dict[str, object]:
    rows = json.loads(stdout or "[]")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    return {}


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


class EgressNetwork:
    """Owns the ``egress: llm`` private network, allowlist proxy sidecar, and verification."""

    def __init__(
        self,
        *,
        mode: str | None,
        allowlist: tuple[str, ...],
        platform: str,
        docker_cli: DockerCli = docker,
        ensure_image_fn: Callable[..., str] | None = None,
        extra_no_proxy: tuple[str, ...] = (),
    ) -> None:
        self.mode = mode
        self.allowlist = allowlist
        self.extra_no_proxy = tuple(str(h).strip() for h in extra_no_proxy if str(h).strip())
        self._platform = platform
        self._docker = docker_cli
        self._ensure_image = ensure_image_fn
        self.owner: str | None = uuid.uuid4().hex if mode == "llm" else None
        self.network: str | None = None
        self.network_id: str | None = None
        self.proxy: str | None = None
        self.proxy_url: str | None = None
        self._sidecar_containers: list[str] = []

    @property
    def enabled(self) -> bool:
        return self.mode == "llm"

    def owner_label_flags(self) -> list[str]:
        if not self.owner:
            return []
        return ["--label", f"{EGRESS_OWNER_LABEL}={self.owner}"]

    def env_vars(self) -> dict[str, str]:
        return proxy_env_vars(self.proxy_url, extra_no_proxy=self.extra_no_proxy)

    def handle_fields(self) -> dict[str, object]:
        return {
            "egress_network": self.network,
            "egress_network_id": self.network_id,
            "egress_proxy_container": self.proxy,
            "egress_owner": self.owner,
        }

    def reject_unsupported(
        self,
        *,
        network: str,
        network_mode_set: bool,
        on_compose_network: bool,
        service: str | None,
    ) -> None:
        """``egress: llm`` needs one ordinary bridge attachment it can take away."""
        if not self.enabled:
            return
        if network != "bridge":
            raise EnvironmentFailure(
                "environment_options_invalid",
                f"egress: llm requires the default bridge network, got network={network!r}",
            )
        if network_mode_set:
            raise EnvironmentFailure(
                "environment_options_invalid",
                "egress: llm cannot be combined with network_mode",
            )
        if service is not None or (on_compose_network and not self.extra_no_proxy):
            raise EnvironmentFailure(
                "environment_options_invalid",
                "egress: llm cannot be combined with a compose sidecar network",
            )
        if not self.allowlist:
            raise EnvironmentFailure(
                "environment_options_invalid",
                "egress: llm requires at least one bound base_url host",
            )

    async def cut_over(
        self,
        container: str,
        *,
        probe_exec: ProbeExecFn,
        compose_network: str | None = None,
        compose_sidecars: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Move *container* onto a private internal network backed by the allowlist proxy."""
        if not self.enabled:
            return
        # Names and the ownership token are recorded before any daemon call, so
        # a create that succeeds but a start that fails or times out still
        # leaves something teardown can find and remove.
        self.network = f"ageval-egress-{uuid.uuid4().hex[:12]}"
        self.proxy = f"ageval-egress-proxy-{uuid.uuid4().hex[:12]}"
        disconnect_net = compose_network if compose_network else "bridge"
        try:
            proxy_ip = self._create_network(prefixlen=28 if compose_sidecars else 29)
            self._start_sidecar(proxy_ip)
            self._attach_compose_sidecars(compose_sidecars)
            self._join_network(container, disconnect_network=disconnect_net)
            self._verify_membership(container)
            await self._await_ready(proxy_ip, container, probe_exec=probe_exec)
            self.network_id = network_id_of(self.network, self._docker)
        except (EnvironmentFailure, subprocess.TimeoutExpired):
            self.teardown(container)
            raise
        self.proxy_url = f"http://{proxy_ip}:{PROXY_PORT}"

    async def verify_for_attach(
        self,
        handle: Mapping[str, object],
        cid: str,
        *,
        probe_exec: ProbeExecFn,
    ) -> EgressIdentity | None:
        """Verify a recorded box without mutating this instance's state."""
        if not self.enabled:
            return None
        network = str(handle.get("egress_network") or "").strip()
        network_id = str(handle.get("egress_network_id") or "").strip()
        proxy = str(handle.get("egress_proxy_container") or "").strip()
        owner = str(handle.get("egress_owner") or "").strip()
        if not network or not network_id or not proxy or not owner:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded docker box has no complete egress identity; refusing to resume",
            )
        # Network and sidecar identity first, then the solver must belong to the
        # same Attempt, then a bounded readiness probe — all before any adoption.
        self._verify_recorded_network(network, network_id, owner)
        proxy_ip = self._verify_recorded_proxy(proxy, network, network_id, owner)
        self._verify_recorded_solver(cid, owner, network, network_id)
        await self._await_ready(proxy_ip, cid, probe_exec=probe_exec)
        return EgressIdentity(
            network=network,
            network_id=network_id,
            proxy=proxy,
            owner=owner,
            proxy_url=f"http://{proxy_ip}:{PROXY_PORT}",
        )

    def adopt(self, identity: EgressIdentity | None) -> None:
        """Commit verified egress identity onto this host."""
        if identity is None:
            self.network = None
            self.network_id = None
            self.proxy = None
            self.proxy_url = None
            return
        self.network = identity.network
        self.network_id = identity.network_id
        self.proxy = identity.proxy
        self.owner = identity.owner
        self.proxy_url = identity.proxy_url

    def teardown(self, container: str | None) -> None:
        """Remove the sidecar and the private network, including partial startup."""
        network = self.network
        proxy = self.proxy
        sidecars = list(self._sidecar_containers)
        self.network = None
        self.network_id = None
        self.proxy = None
        self.proxy_url = None
        self._sidecar_containers.clear()
        if network and container:
            self._docker("network", "disconnect", "-f", network, container, timeout=60.0)
        if network:
            for sidecar_cid in sidecars:
                self._docker("network", "disconnect", "-f", network, sidecar_cid, timeout=60.0)
        if proxy:
            self._docker("rm", "-f", proxy, timeout=120.0)
        if network:
            self._docker("network", "rm", network, timeout=120.0)

    def _create_network(self, *, prefixlen: int = 29) -> str:
        """Create one private IPv4 bridge with no gateway; return the proxy's address."""
        assert self.network is not None
        subnet = pick_egress_subnet(self._docker, prefixlen=prefixlen)
        created = self._docker(
            "network",
            "create",
            "--driver",
            "bridge",
            "--internal",
            "--subnet",
            str(subnet),
            "--ipv6=false",
            "--opt",
            "com.docker.network.bridge.gateway_mode_ipv4=isolated",
            "--label",
            f"{EGRESS_OWNER_LABEL}={self.owner}",
            self.network,
            timeout=120.0,
        )
        if created.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "could not create the private egress network: "
                f"{(created.stderr or created.stdout).strip()[-300:]}",
            )
        hosts = list(subnet.hosts())
        if len(hosts) < 2:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"private egress subnet {subnet} has no room for a proxy and a solver",
            )
        return str(hosts[1])

    def _start_sidecar(self, proxy_ip: str) -> None:
        """Start the proxy sidecar: private address only, no published port, no daemon socket."""
        assert self.network is not None
        assert self.proxy is not None
        ensure_fn = self._ensure_image or ensure_egress_image
        tag = ensure_fn(platform=self._platform)
        created = self._docker(
            "create",
            "--name",
            self.proxy,
            "--network",
            self.network,
            "--ip",
            proxy_ip,
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
            # A userspace forwarder, not a router: never a second hop out.
            "--sysctl",
            "net.ipv4.ip_forward=0",
            "--label",
            f"{EGRESS_OWNER_LABEL}={self.owner}",
            tag,
            proxy_ip,
            str(PROXY_PORT),
            ",".join(self.allowlist),
            timeout=180.0,
        )
        if created.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"egress proxy create failed: {(created.stderr or created.stdout).strip()[-300:]}",
            )
        started = self._docker("start", self.proxy, timeout=120.0)
        if started.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"egress proxy start failed: {(started.stderr or started.stdout).strip()[-300:]}",
            )
        # Upstream reachability is added after the listener is bound to the
        # private address, so the proxy never serves the ordinary bridge.
        attached = self._docker("network", "connect", "bridge", self.proxy, timeout=60.0)
        if attached.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "egress proxy could not join the upstream network: "
                f"{(attached.stderr or attached.stdout).strip()[-300:]}",
            )

    def _attach_compose_sidecars(self, sidecars: Sequence[tuple[str, str]]) -> None:
        assert self.network is not None
        for alias, cid in sidecars:
            attached = self._docker(
                "network",
                "connect",
                "--alias",
                alias,
                self.network,
                cid,
                timeout=60.0,
            )
            if attached.returncode != 0:
                raise EnvironmentFailure(
                    "environment_egress_failed",
                    f"compose MCP sidecar {alias!r} could not join the private egress network: "
                    f"{(attached.stderr or attached.stdout).strip()[-300:]}",
                )
            self._sidecar_containers.append(cid)

    def _join_network(self, container: str, *, disconnect_network: str = "bridge") -> None:
        assert self.network is not None
        joined = self._docker("network", "connect", self.network, container, timeout=60.0)
        if joined.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "solver could not join the private egress network: "
                f"{(joined.stderr or joined.stdout).strip()[-300:]}",
            )
        left = self._docker("network", "disconnect", disconnect_network, container, timeout=60.0)
        if left.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"solver could not leave {disconnect_network!r}: "
                f"{(left.stderr or left.stdout).strip()[-300:]}",
            )

    def _verify_membership(self, container: str) -> None:
        """The solver must hold exactly the private attachment, nothing else."""
        found = self._docker("inspect", "-f", _NETWORKS_FORMAT, container, timeout=60.0)
        names = sorted((found.stdout or "").split())
        if found.returncode != 0 or names != [self.network]:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"solver networks after cutover are {names}, expected [{self.network}]",
            )

    async def _await_ready(
        self,
        proxy_ip: str,
        container: str,
        *,
        probe_exec: ProbeExecFn,
    ) -> None:
        """Bounded readiness check from inside the solver namespace."""
        script = (
            "import socket\n"
            f"socket.create_connection(({proxy_ip!r}, {PROXY_PORT}), timeout=3.0).close()\n"
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + EGRESS_READY_SECONDS
        detail = "no attempt"
        while True:
            result = await probe_exec(container, ["python3", "-c", script])
            if result.ok:
                return
            detail = (result.stderr or result.stdout or "").strip()[-200:]
            if loop.time() >= deadline:
                break
            await asyncio.sleep(1.0)
        raise EnvironmentFailure(
            "environment_egress_failed",
            f"solver cannot reach the egress proxy at {proxy_ip}:{PROXY_PORT}: {detail}",
        )

    def _verify_recorded_network(self, network: str, network_id: str, owner: str) -> None:
        """The recorded id must still be that private, isolated, IPv4-only network."""
        found = self._docker("network", "inspect", network_id, timeout=60.0)
        if found.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network is absent; refusing to resume",
            )
        row = _inspect_first_row(found.stdout or "[]")
        options = _as_dict(row.get("Options"))
        labels = _as_dict(row.get("Labels"))
        if row.get("Id") != network_id or row.get("Name") != network:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network id and name disagree; refusing to resume",
            )
        if labels.get(EGRESS_OWNER_LABEL) != owner:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network is not owned by this attempt; refusing to resume",
            )
        if row.get("Internal") is not True:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network is not internal; refusing to resume",
            )
        if row.get("EnableIPv6") is not False:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network is not IPv4-only; refusing to resume",
            )
        if options.get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress network gateway is not isolated; refusing to resume",
            )

    def _verify_recorded_proxy(self, proxy: str, network: str, network_id: str, owner: str) -> str:
        """The sidecar must be ours, running, and attached to that same network."""
        found = self._docker("inspect", proxy, timeout=60.0)
        if found.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress proxy is absent; refusing to resume",
            )
        row = _inspect_first_row(found.stdout or "[]")
        if _as_dict(row.get("State")).get("Running") is not True:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress proxy is not running; refusing to resume",
            )
        labels = _as_dict(_as_dict(row.get("Config")).get("Labels"))
        if labels.get(EGRESS_OWNER_LABEL) != owner:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress proxy is not owned by this attempt; refusing to resume",
            )
        nets = _as_dict(_as_dict(row.get("NetworkSettings")).get("Networks"))
        if set(nets) - {network, "bridge"}:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"recorded egress proxy sits on unexpected networks {sorted(nets)}",
            )
        attachment = _as_dict(nets.get(network))
        address = str(attachment.get("IPAddress") or "")
        if attachment.get("NetworkID") != network_id or not address:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded egress proxy is not on the recorded private network",
            )
        return address

    def _verify_recorded_solver(
        self,
        cid: str,
        owner: str,
        network: str,
        network_id: str,
    ) -> None:
        """The solver must be ours and hold exactly the recorded attachment."""
        found = self._docker("inspect", cid, timeout=60.0)
        if found.returncode != 0:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded solver is absent; refusing to resume",
            )
        row = _inspect_first_row(found.stdout or "[]")
        labels = _as_dict(_as_dict(row.get("Config")).get("Labels"))
        if labels.get(EGRESS_OWNER_LABEL) != owner:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded solver is not owned by this attempt; refusing to resume",
            )
        nets = _as_dict(_as_dict(row.get("NetworkSettings")).get("Networks"))
        if set(nets) != {network}:
            raise EnvironmentFailure(
                "environment_egress_failed",
                f"recorded solver networks are {sorted(nets)}, expected [{network}]",
            )
        if _as_dict(nets.get(network)).get("NetworkID") != network_id:
            raise EnvironmentFailure(
                "environment_egress_failed",
                "recorded solver attachment is not the recorded private network",
            )


__all__ = [
    "EGRESS_OWNER_LABEL",
    "EGRESS_READY_SECONDS",
    "LOOPBACK_NO_PROXY",
    "EgressIdentity",
    "EgressNetwork",
    "ProbeExecFn",
    "discard_owned_egress",
    "existing_ipv4_subnets",
    "is_solver_owned",
    "network_id_of",
    "owned_by",
    "parse_allowlist",
    "pick_egress_subnet",
    "proxy_env_vars",
]
