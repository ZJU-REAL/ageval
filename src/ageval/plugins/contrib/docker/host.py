"""DockerHost — the ``docker`` environment kind.

Slim coordinator for container lifecycle, ``docker exec``, and ``attach_stdio``.
Orthogonal mechanics live in sibling modules:
- ``compose.py``: compose sidecar lifecycle, ``network_mode`` parity, aliases
- ``egress_net.py``: ``egress: llm`` private network, proxy wiring & cleanup
- ``gpu.py`` & ``resources.py``: NVIDIA GPU probing and container resource flags
- ``transfer.py``: bind-mount / tar / cp upload & download and ownership recovery
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

from ageval.environments.box_state import (
    ENV_STATE_DIR,
    INFLIGHT_OUTPUT_NAME,
    ensure_state_dir,
    host_state_dir,
    probe_box,
    write_last_exit,
)
from ageval.environments.protocol import (
    ARTIFACTS_PATH,
    EVALUATION_PATH,
    HOME_PATH,
    WORKSPACE_PATH,
    BoxSpec,
    EnvironmentCapabilities,
    EnvironmentFailure,
    ExecResult,
    Placement,
    ProbeStatus,
)
from ageval.plugins.base import BaseEnvironment
from ageval.plugins.contrib.docker import compose, egress_net, gpu, resources, transfer
from ageval.plugins.contrib.docker.images import (
    daemon_available,
    docker,
    host_platform,
    resolve_image,
)
from ageval.plugins.contrib.docker.transfer import BOX_ROOT
from ageval.plugins.decorators import environment_plugin

ATTEMPT_UID = 10001
ATTEMPT_GID = 10001
_MAX_STREAM_BYTES = 256 * 1024
_PYTHON_VERSION_RE = re.compile(r"^\d+\.\d+$")

# Daemon locators needed by the docker CLI itself; never projected into containers.
_DAEMON_ENV_KEYS = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
    "SSL_CERT_FILE",
)


class DockerStdio:
    """Live pipe to a ``docker exec -i`` process."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process = process
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.stderr = process.stderr
        self._stderr_tail = bytearray()

    def terminate(self) -> None:
        if self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self._process.kill()

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def drain_stderr(self, cap: int = 8000) -> None:
        """Continuously read stderr so the child never blocks on a full pipe."""
        buf = bytearray()

        def _run() -> None:
            err = self._process.stderr
            if err is None:
                return
            try:
                while chunk := err.read(4096):
                    buf.extend(chunk)
                    if len(buf) > cap:
                        del buf[: len(buf) - cap]
            except (OSError, ValueError):
                pass

        self._stderr_tail = buf
        threading.Thread(target=_run, daemon=True).start()


@environment_plugin(priority=100, source="first-party")
class DockerHost(BaseEnvironment):
    """A long-lived container per Attempt, driven by the docker CLI."""

    kind = "docker"
    python_command = ("python3",)
    capabilities = EnvironmentCapabilities(
        exec=True,
        upload=True,
        download=True,
        attach_stdio=True,
        uid_gid=True,
        path_views=True,
        compose=True,
    )

    def __init__(
        self,
        *,
        spec: BoxSpec,
        options: Mapping[str, object] | None = None,
        plugin_layers: Sequence[tuple[str, str, str, str]] = (),
    ) -> None:
        opts = dict(options or {})
        self._plugin_layers = tuple(plugin_layers)
        self._root = spec.attempt_root.expanduser().resolve(strict=False)
        self._task_root = spec.task_root.resolve(strict=False)
        self._repo_root = spec.repo_root.resolve(strict=False)
        self._dockerfile = spec.dockerfile
        self._build_context = spec.build_context
        self._align_app = bool(opts.get("align_app"))
        self._workdir = _text(opts.get("workdir")) or WORKSPACE_PATH
        self._declared_image = _text(opts.get("image") or opts.get("docker_image"))
        self._platform = _text(opts.get("platform")) or host_platform()
        self._network = _text(opts.get("network")) or "bridge"
        self._user = _box_user(opts.get("user"))
        self._python_version = _box_python_version(opts.get("python_version"))
        self._resources = resources.resources_from_options(opts)
        self._compose = compose.ComposeManager(
            task_root=self._task_root,
            compose_file=spec.compose_file,
            drop_compose_main=bool(opts.get("drop_compose_main")),
            options=opts,
            docker_cli=self._docker_sync,
            run_docker=self._run_docker_async,
        )
        self._egress_net = egress_net.EgressNetwork(
            mode=_text(opts.get("egress")),
            allowlist=egress_net.parse_allowlist(opts.get("egress_allowlist")),
            platform=self._platform,
            docker_cli=self._docker_sync,
            extra_no_proxy=egress_net.parse_allowlist(opts.get("egress_mcp_compose_hosts")),
        )
        self._compose_network: str | None = None
        self._transfer = transfer.DockerTransfer(
            root=self._root,
            compose=self._compose,
            run_docker=self._run_docker_async,
            exec_in_box=self._exec_for_transfer,
            cli_env=self._cli_env,
        )
        self._container: str | None = None
        self._image: str | None = None
        self._started = False
        self._stopped = False
        self.reattached = False
        self._attached: list[DockerStdio] = []

    # --- lifecycle -----------------------------------------------------------

    async def preflight(self) -> None:
        if not daemon_available():
            raise EnvironmentFailure(
                "environment_preflight_failed",
                "the docker daemon is not reachable from this machine",
            )
        self._root.parent.mkdir(parents=True, exist_ok=True)

    async def start(self, *, force_build: bool = False) -> None:
        if self._started:
            raise EnvironmentFailure("environment_already_started", "docker box already started")
        parity = self._compose.resolve_parity()
        self._compose.validate_service_network(parity, egress=self._egress_net.mode)
        transfer.prepare_work_root(self._root)
        tag, _digest = resolve_image(
            task_root=self._task_root or self._repo_root,
            dockerfile_rel=self._dockerfile,
            declared_image=self._declared_image,
            platform=self._platform,
            force_build=force_build,
            plugin_layers=self._plugin_layers,
            python_version=self._python_version,
            context_rel=self._build_context,
        )
        self._image = tag
        # Resolve CPU / memory / GPU before any container or compose project exists.
        inventory = gpu.resolve_gpu_inventory(self._resources.gpus)
        resource_args = resources.docker_run_resource_args(self._resources, inventory)
        plan = self._compose.start_for_attempt(base_network=self._network, parity=parity)
        self._egress_net.reject_unsupported(
            network=self._network,
            network_mode_set=self._compose.network_mode_set,
            on_compose_network=plan.on_compose_network,
            service=plan.service,
        )
        self._compose_network = plan.network if plan.on_compose_network else None
        name = f"ageval-{uuid.uuid4().hex[:12]}"
        run_argv = [
            "run",
            "-d",
            "--name",
            name,
            *self._egress_net.owner_label_flags(),
            "--user",
            self._user,
            "--security-opt",
            "no-new-privileges",
            *plan.network_flags,
            *resource_args,
            *plan.parity_flags,
            *self._volume_flags(),
            "-w",
            self._workdir,
            "--entrypoint",
            "sh",
            tag,
            "-c",
            "while :; do sleep 3600; done",
        ]
        started = self._docker_sync(*run_argv)
        if started.returncode != 0:
            raise EnvironmentFailure(
                "environment_start_failed",
                f"docker run failed: {(started.stderr or started.stdout).strip()[-500:]}",
            )
        container = (started.stdout or "").strip() or name
        if self._align_app:
            transfer.align_workspace_app(container, docker_cli=self._docker_sync)
        self._container = container
        self._started = True
        self.reattached = False

    async def stop(self, *, delete: bool) -> None:
        if self._stopped:
            return
        self._stopped = True
        for pipe in self._attached:
            pipe.terminate()
        self._attached.clear()
        self._compose.stop()
        if self._container is not None:
            self._docker_sync("rm", "-f", self._container, timeout=120.0)
        self._egress_net.teardown(self._container)
        if delete and self._root.is_dir():
            shutil.rmtree(self._root, ignore_errors=True)
        if delete and self.state_root.is_dir():
            shutil.rmtree(self.state_root, ignore_errors=True)

    async def discard(self, handle: Mapping[str, object]) -> None:
        """Remove a container recorded on a previous Attempt. The bind root stays."""
        container_id = str(handle.get("container_id") or "").strip()
        owner = str(handle.get("egress_owner") or "").strip()
        solver_owned = egress_net.is_solver_owned(container_id, owner, docker_cli=self._docker_sync)
        if container_id and solver_owned:
            self._docker_sync("rm", "-f", container_id, timeout=60.0)
        compose.discard_compose_project(
            str(handle.get("compose_project") or ""),
            docker_cli=self._docker_sync,
        )
        if owner and not solver_owned:
            return
        egress_net.discard_owned_egress(handle, docker_cli=self._docker_sync)

    def runtime_handle(self) -> dict[str, object]:
        return {
            "container_id": self._container,
            "compose_project": self._compose.project,
            **self._egress_net.handle_fields(),
        }

    async def probe(self, handle: Mapping[str, object]) -> ProbeStatus:
        cid = str(handle.get("container_id") or "").strip()
        if not cid or not _container_running(cid, docker_cli=self._docker_sync):
            return ProbeStatus(status="absent")
        return probe_box(
            self._root,
            pid_alive=lambda pid: _pid_in_container(cid, pid, docker_cli=self._docker_sync),
            state=self.state_root,
        )

    async def attach(self, handle: Mapping[str, object]) -> None:
        """Adopt a recorded box only after every fact about it is verified."""
        cid = str(handle.get("container_id") or "").strip()
        if not cid or not _container_running(cid, docker_cli=self._docker_sync):
            raise EnvironmentFailure("environment_absent", "docker container is absent")
        identity = await self._egress_net.verify_for_attach(
            handle, cid, probe_exec=self._probe_exec
        )
        self._container = cid
        self._compose.adopt_project(handle.get("compose_project"))
        self._root.mkdir(parents=True, exist_ok=True)
        for rel in ("workspace", "home", "artifacts"):
            (self._root / rel).mkdir(parents=True, exist_ok=True)
        self.state_root.mkdir(parents=True, exist_ok=True)
        self._egress_net.adopt(identity)
        self._started = True
        self._stopped = False
        self.reattached = True

    async def cut_over_egress(self) -> None:
        """Restore bind write access after setup.sh, then apply ``egress: llm`` cutover."""
        self._assert_started()
        assert self._container is not None
        await transfer.restore_workspace_host_writable(self._exec_for_transfer)
        compose_sidecars: list[tuple[str, str]] = []
        if self._compose_network and self._egress_net.extra_no_proxy:
            for alias in self._egress_net.extra_no_proxy:
                if "." in alias:
                    continue
                cid = self._compose.sidecar_container_id(alias)
                compose_sidecars.append((alias, cid))
        await self._egress_net.cut_over(
            self._container,
            probe_exec=self._probe_exec,
            compose_network=self._compose_network,
            compose_sidecars=compose_sidecars,
        )

    # --- transport -----------------------------------------------------------

    async def exec(
        self,
        command: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_sec: float | None = None,
        user: str | None = None,
        service: str | None = None,
        request_id: str | None = None,
    ) -> ExecResult:
        self._assert_started()
        argv = [str(part) for part in command]
        if not argv:
            raise EnvironmentFailure("environment_exec_invalid", "exec requires a command")
        if service is not None:
            return await self._compose.exec_in_service(service, argv, timeout_sec=timeout_sec)
        assert self._container is not None
        child_env = dict(env or {})
        if request_id:
            child_env["AGEVAL_EXEC_REQUEST"] = request_id
            argv = _exec_pid_wrapper(argv)
        prefix = [
            "exec",
            "-u",
            user or self._user,
            "-w",
            cwd or WORKSPACE_PATH,
            *self._env_flags(child_env),
            self._container,
        ]
        result = await self._run_docker(prefix + argv, timeout_sec=timeout_sec)
        if request_id:
            folder = ensure_state_dir(self.state_root)
            (folder / INFLIGHT_OUTPUT_NAME).write_text(
                f"{result.stdout}{result.stderr}", encoding="utf-8"
            )
            write_last_exit(
                self.state_root,
                {
                    "request_id": request_id,
                    "exit_code": result.exit_code,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                },
            )
        return result

    async def upload(self, source: Path, dest: str, *, service: str | None = None) -> None:
        self._assert_started()
        assert self._container is not None
        await self._transfer.upload(source, dest, container=self._container, service=service)

    async def download(self, source: str, dest: Path, *, service: str | None = None) -> None:
        self._assert_started()
        assert self._container is not None
        await self._transfer.download(source, dest, container=self._container, service=service)

    async def attach_stdio(
        self,
        argv: Sequence[str],
        *,
        placement: Placement,
        env: Mapping[str, str] | None = None,
        request_id: str | None = None,
    ) -> DockerStdio:
        """Start a foreground process in the container and hand back its pipes."""
        self._assert_started()
        parts = [str(part) for part in argv]
        if not parts:
            raise EnvironmentFailure("environment_attach_invalid", "attach_stdio requires argv")
        assert self._container is not None
        child_env = {"HOME": placement.home, **dict(env or {})}
        if request_id:
            child_env["AGEVAL_EXEC_REQUEST"] = request_id
            child_env["AGEVAL_STATE_DIR"] = ENV_STATE_DIR
            parts = _exec_pid_wrapper(parts)
        command = [
            "docker",
            "exec",
            "-i",
            "-u",
            placement.user or self._user,
            "-w",
            placement.workdir,
            *self._env_flags(child_env),
            self._container,
            *parts,
        ]
        process = subprocess.Popen(  # noqa: S603 — argv built here from the entry registry
            command,
            env=self._cli_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        pipe = DockerStdio(process)
        pipe.drain_stderr()
        self._attached.append(pipe)
        return pipe

    # --- placement & paths ---------------------------------------------------

    def placement(self) -> Placement:
        """Attach facts. ``target_id`` is the container, opaque above this file."""
        if self._container is None:
            raise EnvironmentFailure("environment_not_started", "docker box is not started")
        return Placement(
            target_id=self._container,
            user=self._user,
            workdir=WORKSPACE_PATH,
            home=HOME_PATH,
        )

    def visible_path(self, box_path: str) -> str:
        return box_path

    @property
    def root(self) -> Path:
        return self._root

    @property
    def state_root(self) -> Path:
        return host_state_dir(self._root)

    def host_path(self, box_path: str) -> Path:
        return transfer.host_path(self._root, box_path)

    def ensure_attempt_dirs(self, paths: Sequence[str]) -> None:
        self._assert_started()
        transfer.ensure_attempt_dirs(self._root, paths)

    # --- internal plumbing ---------------------------------------------------

    def _docker_sync(self, *args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        return docker(*args, timeout=timeout)

    async def _run_docker_async(
        self, args: Sequence[str], *, timeout_sec: float | None
    ) -> ExecResult:
        return await self._run_docker(args, timeout_sec=timeout_sec)

    async def _exec_for_transfer(
        self,
        command: Sequence[str],
        *,
        timeout_sec: float | None = None,
        service: str | None = None,
    ) -> ExecResult:
        return await self.exec(command, timeout_sec=timeout_sec, service=service)

    async def _probe_exec(self, container: str, argv: Sequence[str]) -> ExecResult:
        """One ``docker exec`` against an explicit box, with no adoption state."""
        cmd = [
            "exec",
            "-u",
            self._user,
            "-w",
            WORKSPACE_PATH,
            *self._env_flags(None),
            container,
            *[str(part) for part in argv],
        ]
        return await self._run_docker(cmd, timeout_sec=15.0)

    def _volume_flags(self) -> list[str]:
        """Bind mounts (never the docker daemon socket)."""
        self.state_root.mkdir(parents=True, exist_ok=True)
        transfer.make_box_writable(self.state_root)
        return ["-v", f"{self._root}:{BOX_ROOT}", "-v", f"{self.state_root}:{ENV_STATE_DIR}"]

    def _env_flags(self, env: Mapping[str, str] | None) -> list[str]:
        """Caller env plus box path publication and proxy vars; never daemon locators."""
        projected = {
            "AGEVAL_WORKSPACE": WORKSPACE_PATH,
            "AGEVAL_ARTIFACTS": ARTIFACTS_PATH,
            "AGEVAL_EVALUATION": EVALUATION_PATH,
            **{k: v for k, v in (env or {}).items() if k not in _DAEMON_ENV_KEYS and v},
            **self._egress_net.env_vars(),
        }
        flags: list[str] = []
        for key, value in projected.items():
            flags.extend(["-e", f"{key}={value}"])
        return flags

    def _cli_env(self) -> dict[str, str]:
        """Environment for the docker CLI itself (it must find the daemon)."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        for key in _DAEMON_ENV_KEYS:
            value = os.environ.get(key)
            if value:
                env[key] = value
        return env

    async def _run_docker(self, args: Sequence[str], *, timeout_sec: float | None) -> ExecResult:
        process = await asyncio.create_subprocess_exec(
            "docker",
            *args,
            env=self._cli_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_sec)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            return ExecResult(exit_code=124, stderr="exec timed out")
        return ExecResult(
            exit_code=int(process.returncode or 0),
            stdout=stdout[:_MAX_STREAM_BYTES].decode("utf-8", errors="replace"),
            stderr=stderr[:_MAX_STREAM_BYTES].decode("utf-8", errors="replace"),
            truncated=len(stdout) > _MAX_STREAM_BYTES or len(stderr) > _MAX_STREAM_BYTES,
        )

    def _assert_started(self) -> None:
        if not self._started:
            raise EnvironmentFailure("environment_not_started", "docker box is not started")
        if self._stopped:
            raise EnvironmentFailure("environment_stopped", "docker box is already stopped")


_EXEC_WRAPPER = Path(__file__).with_name("exec_wrapper.sh").read_text(encoding="utf-8")


def _exec_pid_wrapper(argv: list[str]) -> list[str]:
    return ["sh", "-c", _EXEC_WRAPPER, "ageval-exec", *argv]


def _container_running(container_id: str, *, docker_cli: compose.DockerCli = docker) -> bool:
    found = docker_cli("inspect", "-f", "{{.State.Running}}", container_id, timeout=30.0)
    return found.returncode == 0 and (found.stdout or "").strip() == "true"


def _pid_in_container(
    container_id: str, pid: int, *, docker_cli: compose.DockerCli = docker
) -> bool:
    if pid <= 0:
        return False
    found = docker_cli("exec", container_id, "sh", "-c", f"kill -0 {pid}", timeout=15.0)
    return found.returncode == 0


def _box_python_version(raw: object) -> str | None:
    """Job ``environment_options.python_version``. None = the official 3.12 base."""
    if raw is None:
        return None
    text = _text(raw)
    if text is None or not _PYTHON_VERSION_RE.fullmatch(text):
        raise EnvironmentFailure(
            "environment_options_invalid",
            "docker environment_options.python_version must be a CPython minor "
            f'like "3.13", got {raw!r}',
        )
    return text


def _box_user(raw: object) -> str:
    """Job ``environment_options.user``. Default is the Attempt uid, not root."""
    if raw is None or raw == "":
        return f"{ATTEMPT_UID}:{ATTEMPT_GID}"
    text = _text(raw)
    if text is None:
        raise EnvironmentFailure(
            "environment_options_invalid",
            "docker environment_options.user must be root, a uid, or uid:gid",
        )
    lowered = text.lower()
    if lowered in {"root", "0", "0:0"}:
        return "0:0"
    if ":" in text:
        uid, _, gid = text.partition(":")
        if uid.isdigit() and gid.isdigit():
            return f"{int(uid)}:{int(gid)}"
    elif text.isdigit():
        uid = int(text)
        return f"{uid}:{uid}"
    raise EnvironmentFailure(
        "environment_options_invalid",
        f"docker environment_options.user must be root, a uid, or uid:gid, got {text!r}",
    )


def _text(raw: object) -> str | None:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


__all__ = ["BOX_ROOT", "DockerHost", "DockerStdio"]
