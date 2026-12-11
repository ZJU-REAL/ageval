"""NVIDIA GPU probe, device selection, and ``docker run --gpus`` flags.

A required GPU is resolved before any container starts: a missing ``nvidia-smi``
binary, failed probe, or insufficient matching devices raises
``EnvironmentFailure("environment_gpu_unavailable", ...)``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ageval.environments.protocol import EnvironmentFailure


@dataclass(frozen=True, slots=True)
class GpuDevice:
    """One GPU ``nvidia-smi`` listed."""

    index: int
    name: str


def query_gpu_inventory() -> tuple[GpuDevice, ...]:
    """GPUs visible to ``nvidia-smi``. A missing or failed probe is unavailable."""
    try:
        completed = subprocess.run(  # noqa: S603 — fixed nvidia-smi query, no shell
            ["nvidia-smi", "--query-gpu=index,name", "--format=csv,noheader"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise EnvironmentFailure(
            "environment_gpu_unavailable",
            "nvidia-smi is not available on this docker host",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise EnvironmentFailure(
            "environment_gpu_unavailable",
            "nvidia-smi did not answer on this docker host",
        ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-300:]
        raise EnvironmentFailure(
            "environment_gpu_unavailable",
            f"nvidia-smi failed on this docker host: {detail}",
        )
    return parse_gpu_inventory(completed.stdout or "")


def parse_gpu_inventory(text: str) -> tuple[GpuDevice, ...]:
    """Parse ``nvidia-smi --query-gpu=index,name --format=csv,noheader``."""
    devices: list[GpuDevice] = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        index_text, _, name = raw.partition(",")
        index_text = index_text.strip()
        name = name.strip()
        if not index_text.isdigit() or not name:
            continue
        devices.append(GpuDevice(index=int(index_text), name=name))
    return tuple(devices)


def select_gpus(
    inventory: Sequence[GpuDevice],
    *,
    count: int,
    types: tuple[str, ...],
) -> tuple[GpuDevice, ...]:
    """Choose *count* devices from *inventory*, filtered by *types* substrings."""
    pool = list(inventory)
    if types:
        wanted = tuple(token.casefold() for token in types)
        pool = [
            device for device in pool if any(token in device.name.casefold() for token in wanted)
        ]
    if len(pool) < count:
        visible = ", ".join(device.name for device in inventory) or "none"
        if types:
            need = f"need {count} GPU(s) matching {', '.join(types)}"
        else:
            need = f"need {count} GPU(s)"
        raise EnvironmentFailure(
            "environment_gpu_unavailable",
            f"docker host cannot provide the required GPU ({need}; visible: {visible})",
        )
    return tuple(pool[:count])


def gpu_run_flags(
    *,
    count: int,
    types: tuple[str, ...],
    inventory: Sequence[GpuDevice],
) -> list[str]:
    """``docker run`` GPU flags for *count* / *types* against *inventory*."""
    if count <= 0:
        return []
    chosen = select_gpus(inventory, count=count, types=types)
    if types:
        indexes = ",".join(str(device.index) for device in chosen)
        return ["--gpus", f"device={indexes}"]
    return ["--gpus", f"count={count}"]


def resolve_gpu_inventory(
    gpus: int,
    *,
    query: Callable[[], Sequence[GpuDevice]] | None = None,
) -> tuple[GpuDevice, ...]:
    """Probe GPUs only when at least one GPU is requested."""
    if gpus <= 0:
        return ()
    probe = query or query_gpu_inventory
    return tuple(probe())


__all__ = [
    "GpuDevice",
    "gpu_run_flags",
    "parse_gpu_inventory",
    "query_gpu_inventory",
    "resolve_gpu_inventory",
    "select_gpus",
]
