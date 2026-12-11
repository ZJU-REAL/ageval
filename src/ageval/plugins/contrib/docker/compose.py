"""Docker Compose sidecar lifecycle, ``network_mode`` parity, and aliases.

Sidecars come up via ``docker compose up -d`` while the Attempt stays a
separate ``docker run``. Joining the compose project network registers the
Attempt as ``main`` so sidecars can dial it by name; ``network_mode:
service:<name>`` instead shares that sidecar's network namespace.
"""

from __future__ import annotations

import re
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ageval.environments.protocol import EnvironmentFailure, ExecResult
from ageval.plugins.contrib.docker.compose_parity import (
    AttemptParity,
    compose_declares_services,
    is_runtime_compose,
    prepare_runtime_compose,
    resolve_attempt_parity,
)
from ageval.plugins.contrib.docker.images import docker
from ageval.plugins.contrib.docker.resources import write_sidecar_overlay

# Sidecars dial the agent container by this DNS name when the Attempt joins
# the compose project network.
COMPOSE_ATTEMPT_ALIAS = "main"
COMPOSE_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


class DockerCli(Protocol):
    """Synchronous ``docker`` CLI invocation."""

    def __call__(self, *args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]: ...


class RunDockerFn(Protocol):
    """Asynchronous ``docker`` CLI invocation returning an ``ExecResult``."""

    async def __call__(
        self,
        args: Sequence[str],
        *,
        timeout_sec: float | None,
    ) -> ExecResult: ...


@dataclass(frozen=True, slots=True)
class ComposeNetworkPlan:
    """Resolved network flags and parity flags for one Attempt container."""

    network: str
    on_compose_network: bool
    service: str | None
    network_flags: tuple[str, ...]
    parity_flags: tuple[str, ...]


def parity_run_flags(parity: AttemptParity) -> list[str]:
    """``docker run`` flags implied by compose ``main`` parity."""
    flags: list[str] = []
    for cap in parity.cap_add:
        flags.extend(["--cap-add", cap])
    for key, value in parity.environment:
        flags.extend(["-e", f"{key}={value}"])
    return flags


def discard_compose_project(project: str, *, docker_cli: DockerCli = docker) -> None:
    """Tear down a previously recorded compose project by name."""
    cleaned = project.strip()
    if cleaned:
        docker_cli("compose", "-p", cleaned, "down", timeout=120.0)


class ComposeManager:
    """Owns compose sidecar lifecycle, network_mode resolution, and service exec/cp."""

    def __init__(
        self,
        *,
        task_root: Path,
        compose_file: str | None,
        drop_compose_main: bool,
        options: Mapping[str, object],
        docker_cli: DockerCli = docker,
        run_docker: RunDockerFn | None = None,
    ) -> None:
        self._task_root = task_root
        self.compose_file = compose_file
        self._drop_compose_main = drop_compose_main
        self._network_mode_set = "network_mode" in options
        self._network_mode = options.get("network_mode")
        self._cap_add_set = "cap_add" in options
        self._cap_add = options.get("cap_add")
        self._main_environment_set = "main_environment" in options
        self._main_environment = options.get("main_environment")
        self._docker = docker_cli
        self._run_docker = run_docker
        self.project: str | None = None
        self._overlay: Path | None = None
        self._runtime: Path | None = None

    @property
    def network_mode_set(self) -> bool:
        return self._network_mode_set

    def resolve_parity(self) -> AttemptParity:
        return resolve_attempt_parity(
            task_root=self._task_root,
            compose_file=self.compose_file,
            options=self._parity_options(),
        )

    def _parity_options(self) -> dict[str, object]:
        """Only keys the caller actually set. Omitted keys fall through to the file."""
        options: dict[str, object] = {}
        if self._network_mode_set:
            options["network_mode"] = self._network_mode
        if self._cap_add_set:
            options["cap_add"] = self._cap_add
        if self._main_environment_set:
            options["main_environment"] = self._main_environment
        return options

    def validate_service_network(self, parity: AttemptParity, *, egress: str | None) -> None:
        if parity.service is None:
            return
        if self.compose_file is None:
            raise EnvironmentFailure(
                "environment_start_failed",
                f"network_mode service:{parity.service} requires environment/compose.yaml",
            )
        if egress == "llm":
            raise EnvironmentFailure(
                "environment_options_invalid",
                "network_mode service:* cannot be combined with egress: llm",
            )

    def start_for_attempt(
        self,
        *,
        base_network: str,
        parity: AttemptParity,
    ) -> ComposeNetworkPlan:
        """Bring up sidecars (if any) and compute network + parity ``docker run`` flags."""
        network = base_network
        on_compose_network = False
        if self.compose_file is not None and self.up():
            network = f"{self.project}_default"
            on_compose_network = True
        if parity.service is not None:
            network = f"container:{self.sidecar_container_id(parity.service)}"
            on_compose_network = False
        network_flags = ["--network", network]
        if on_compose_network:
            network_flags.extend(["--network-alias", COMPOSE_ATTEMPT_ALIAS])
        return ComposeNetworkPlan(
            network=network,
            on_compose_network=on_compose_network,
            service=parity.service,
            network_flags=tuple(network_flags),
            parity_flags=tuple(parity_run_flags(parity)),
        )

    def up(self) -> bool:
        """Start sidecars. False when every service (including main) was dropped."""
        assert self.compose_file is not None
        overlay = write_sidecar_overlay(self._task_root / self.compose_file)
        if overlay is not None:
            self._overlay = overlay
        project = f"ageval-{uuid.uuid4().hex[:10]}"
        self.project = project
        runtime = prepare_runtime_compose(
            self._task_root / self.compose_file,
            project,
            drop_main=self._drop_compose_main,
        )
        if is_runtime_compose(runtime):
            self._runtime = runtime
        if not compose_declares_services(runtime):
            self._discard_runtime()
            self.project = None
            self._drop_overlay()
            return False
        result = self._compose("up", "-d")
        if result.returncode != 0:
            self._compose("down", "-v")
            self._discard_runtime()
            self.project = None
            self._drop_overlay()
            raise EnvironmentFailure(
                "environment_compose_failed",
                f"docker compose up failed: {(result.stderr or result.stdout).strip()[-500:]}",
            )
        return True

    def stop(self) -> None:
        """Stop sidecars and delete generated runtime/overlay compose files."""
        if self.project is not None:
            if self.compose_file is not None:
                self._compose("down", "-v")
            else:
                self._docker("compose", "-p", self.project, "down", "-v")
        self._discard_runtime()
        self._drop_overlay()

    def adopt_project(self, project: object) -> None:
        if isinstance(project, str) and project.strip():
            self.project = project.strip()

    def sidecar_container_id(self, service: str) -> str:
        result = self._compose("ps", "-q", service)
        lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
        if result.returncode != 0 or len(lines) != 1:
            raise EnvironmentFailure(
                "environment_start_failed",
                f"compose service {service!r} did not yield one running container",
            )
        return lines[0]

    async def exec_in_service(
        self,
        service: str,
        argv: Sequence[str],
        *,
        timeout_sec: float | None,
    ) -> ExecResult:
        if self.project is None:
            raise EnvironmentFailure(
                "environment_capability_missing",
                f"no compose project is up; exec(service={service!r}) is unavailable",
            )
        assert self.compose_file is not None
        assert self._run_docker is not None
        compose_path = self._runtime or (self._task_root / self.compose_file)
        return await self._run_docker(
            [
                "compose",
                "-p",
                self.project,
                "-f",
                str(compose_path),
                "exec",
                "-T",
                service,
                *argv,
            ],
            timeout_sec=timeout_sec,
        )

    def validate_service(self, service: str) -> str:
        name = service.strip()
        if COMPOSE_SERVICE_RE.fullmatch(name) is None:
            raise EnvironmentFailure(
                "environment_path_invalid",
                f"compose service name is invalid: {service!r}",
            )
        if self.project is None or self.compose_file is None:
            raise EnvironmentFailure(
                "environment_capability_missing",
                f"no compose project is up; transfer(service={name!r}) is unavailable",
            )
        return name

    def remote_ref(self, remote: str, *, service: str) -> str:
        return f"{self.validate_service(service)}:{remote}"

    def cp_argv(self, src: str, dst: str, *, service: str) -> list[str]:
        self.validate_service(service)
        assert self.project is not None
        assert self.compose_file is not None
        return [
            "compose",
            "-p",
            self.project,
            "-f",
            str(self._task_root / self.compose_file),
            "cp",
            src,
            dst,
        ]

    def _drop_overlay(self) -> None:
        path = self._overlay
        self._overlay = None
        if path is not None:
            path.unlink(missing_ok=True)

    def _discard_runtime(self) -> None:
        path = self._runtime
        self._runtime = None
        if path is not None and is_runtime_compose(path):
            path.unlink(missing_ok=True)

    def _compose(self, *args: str) -> subprocess.CompletedProcess[str]:
        assert self.compose_file is not None
        assert self.project is not None
        compose_path = self._runtime or (self._task_root / self.compose_file)
        files = ["-f", str(compose_path)]
        if self._overlay is not None:
            files.extend(["-f", str(self._overlay)])
        return self._docker(
            "compose",
            "-p",
            self.project,
            *files,
            *args,
        )


__all__ = [
    "COMPOSE_ATTEMPT_ALIAS",
    "COMPOSE_SERVICE_RE",
    "ComposeManager",
    "ComposeNetworkPlan",
    "DockerCli",
    "RunDockerFn",
    "discard_compose_project",
    "parity_run_flags",
]
