"""Direct unit tests for the decomposed docker submodules: gpu, compose, egress_net, transfer."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from ageval.environments.protocol import EnvironmentFailure, ExecResult
from ageval.plugins.contrib.docker import compose, egress_net, gpu, transfer


def test_gpu_run_flags_and_resolve_inventory() -> None:
    inv = (
        gpu.GpuDevice(0, "NVIDIA A100-SXM4-80GB"),
        gpu.GpuDevice(1, "NVIDIA H100 80GB HBM3"),
        gpu.GpuDevice(2, "NVIDIA H100 80GB HBM3"),
    )
    assert gpu.resolve_gpu_inventory(0, query=lambda: (_ for _ in ()).throw(AssertionError)) == ()
    assert gpu.resolve_gpu_inventory(1, query=lambda: inv) == inv
    assert gpu.gpu_run_flags(count=0, types=(), inventory=inv) == []
    assert gpu.gpu_run_flags(count=2, types=(), inventory=inv) == ["--gpus", "count=2"]
    assert gpu.gpu_run_flags(count=2, types=("h100",), inventory=inv) == [
        "--gpus",
        "device=1,2",
    ]
    with pytest.raises(EnvironmentFailure) as caught:
        gpu.select_gpus(inv, count=3, types=("H100",))
    assert caught.value.kind == "environment_gpu_unavailable"


def test_compose_manager_lifecycle_and_aliases(tmp_path: Path) -> None:
    env_dir = tmp_path / "environment"
    env_dir.mkdir()
    (env_dir / "compose.yaml").write_text("services:\n  db:\n    image: demo\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        del timeout
        calls.append(tuple(args))
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    mgr = compose.ComposeManager(
        task_root=tmp_path,
        compose_file="environment/compose.yaml",
        drop_compose_main=False,
        options={},
        docker_cli=fake_docker,
    )
    parity = mgr.resolve_parity()
    plan = mgr.start_for_attempt(base_network="bridge", parity=parity)
    assert plan.on_compose_network is True
    assert mgr.project is not None
    assert plan.network == f"{mgr.project}_default"
    assert plan.network_flags == (
        "--network",
        f"{mgr.project}_default",
        "--network-alias",
        compose.COMPOSE_ATTEMPT_ALIAS,
    )
    assert mgr.remote_ref("/tmp/a", service="db") == "db:/tmp/a"
    argv = mgr.cp_argv("db:/tmp/a", "/host/a", service="db")
    assert argv[:4] == ["compose", "-p", mgr.project, "-f"]
    assert argv[-3:] == ["cp", "db:/tmp/a", "/host/a"]

    mgr.stop()
    assert any(call[:1] == ("compose",) and "down" in call for call in calls)


def test_egress_network_helpers_and_env_vars() -> None:
    assert egress_net.parse_allowlist(["api.example.com", " ", "llm.internal"]) == (
        "api.example.com",
        "llm.internal",
    )
    assert egress_net.parse_allowlist("not-a-sequence") == ()
    assert egress_net.proxy_env_vars(None) == {}
    vars_map = egress_net.proxy_env_vars("http://10.1.2.2:3128")
    assert vars_map["HTTP_PROXY"] == "http://10.1.2.2:3128"
    assert vars_map["NO_PROXY"] == egress_net.LOOPBACK_NO_PROXY
    assert vars_map["NODE_USE_ENV_PROXY"] == "1"

    def fake_docker(*args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        del timeout
        if args[:2] == ("network", "ls"):
            return subprocess.CompletedProcess(list(args), 0, stdout="net1\n", stderr="")
        if args[:2] == ("network", "inspect"):
            return subprocess.CompletedProcess(
                list(args), 0, stdout="172.17.0.0/16 fd00::/64 \n", stderr=""
            )
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    subnet = egress_net.pick_egress_subnet(fake_docker)
    assert subnet.prefixlen == 29
    assert str(subnet).startswith("10.")


@pytest.mark.asyncio
async def test_transfer_paths_and_align_workspace_app(tmp_path: Path) -> None:
    assert transfer.host_path(tmp_path, "/attempt/workspace/a.txt") == (
        tmp_path / "workspace" / "a.txt"
    )
    assert transfer.absolute_container_path("/tmp/foo/") == "/tmp/foo"
    with pytest.raises(EnvironmentFailure, match="escapes"):
        transfer.absolute_container_path("/tmp/../etc/passwd")

    seen: list[tuple[str, ...]] = []

    def fail_align(*args: str, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
        del timeout
        seen.append(tuple(args))
        if args[:1] == ("exec",):
            return subprocess.CompletedProcess(list(args), 1, stdout="", stderr="bad /app")
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    with pytest.raises(EnvironmentFailure) as caught:
        transfer.align_workspace_app("box-1", docker_cli=fail_align)
    assert caught.value.kind == "harbor_app_alignment"
    assert any(call == ("rm", "-f", "box-1") for call in seen)

    exec_calls: list[list[str]] = []

    async def fake_exec(
        command: Sequence[str],
        *,
        timeout_sec: float | None = None,
        service: str | None = None,
    ) -> ExecResult:
        del timeout_sec, service
        exec_calls.append([str(part) for part in command])
        return ExecResult(exit_code=0)

    await transfer.restore_workspace_host_writable(fake_exec)
    assert len(exec_calls) == 4
    assert exec_calls[0][:2] == ["chmod", "0777"]
    assert exec_calls[3][0] == "chown"
