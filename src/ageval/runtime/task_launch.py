"""Run the task's own ``run.py`` in a child process of the control plane.

The task drives its Agent session and publishes artifacts; it never touches the
box. That is why the worker is a child here rather than a process inside the
Attempt's box: the Agent is what runs in the box, reached over the Agent Service
socket, and the same arrangement works whether the box is this machine, a
container, or a sandbox on someone else's.

The channel is length-prefixed JSON over the child's own pipes: one launch
message in, one result envelope out.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import struct
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol, cast

from ageval.config.model import thaw
from ageval.environments.protocol import EVALUATION_PATH, WORKSPACE_PATH, EnvironmentFailure
from ageval.evidence.store import TASK_ARTIFACTS_REL
from ageval.runtime.offline import DEFAULT_OFFLINE_ENV, is_offline_agent

WORKER_MODULE = "ageval.runtime.task_worker"
EVAL_WORKER_MODULE = "ageval.runtime.eval_worker"
# Evaluate-phase clock. Distinct from the run worker's task_run_timeout envelope.
EVALUATE_TIMEOUT = "evaluate_timeout"
UNKNOWN_EVALUATE_ENVIRONMENT = "unknown_evaluate_environment"
# stderr is diagnostics; keep the tail that fits in one evidence fact.
_STDERR_TAIL_BYTES = 4000
# Do not let an escaped grandchild inheriting stderr hang worker teardown.
_STDERR_DRAIN_TIMEOUT_SECONDS = 1.0
# Re-read the phase clock often enough that a stall freeze extends this wait.
_PHASE_CLOCK_POLL_SECONDS = 0.25


class TaskLaunchContext(Protocol):
    """Minimal Attempt context surface needed to launch task/eval workers."""

    run_id: str
    trial_id: str
    attempt_id: str
    lock: Any
    host: Any
    evidence: Any
    task_root: Path
    dataset_root: Path
    seed_dir: Path | None
    agent_service: Any

    def remaining_seconds(self) -> float | None: ...

    def record_fact(self, name: str, detail: Any = None) -> None: ...


def named_evaluate_environments(ctx: Any) -> dict[str, dict[str, str]]:
    lock = getattr(ctx, "lock", None)
    refs = thaw(getattr(lock, "resolved_references", None) or {})
    raw = refs.get("evaluation_environments") or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for name, recipe in raw.items():
        if isinstance(name, str) and isinstance(recipe, dict):
            out[name] = {str(key): str(value) for key, value in recipe.items()}
    return out


def workspace_tree_snapshots(ctx: Any, staged: Path) -> list[Path]:
    lock = getattr(ctx, "lock", None)
    if lock is None:
        return []
    refs = thaw(getattr(lock, "resolved_references", None) or {})
    artifacts = {
        str(row.get("id")): row
        for row in (refs.get("artifacts") or [])
        if isinstance(row, dict) and row.get("id")
    }
    out: list[Path] = []
    for inp in refs.get("evaluation_inputs") or []:
        if not isinstance(inp, dict):
            continue
        if str(inp.get("target") or "") != "workspace":
            continue
        aid = str(inp.get("artifact") or "")
        row = artifacts.get(aid) or {}
        if str(row.get("kind") or "") != "tree":
            continue
        snapshot = staged / aid
        if snapshot.is_dir():
            out.append(snapshot)
    return out


async def launch_task_worker(ctx: TaskLaunchContext) -> dict[str, Any]:
    """Run the task entrypoint and return its result envelope."""
    workspace = _worker_workspace(ctx)
    artifacts = ctx.evidence.path("task-artifacts")
    artifacts.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        WORKER_MODULE,
        cwd=str(workspace),
        env=_worker_env(ctx, workspace=workspace, artifacts=artifacts),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert process.stdin is not None
    process.stdin.write(_frame(_launch_message(ctx)))
    await process.stdin.drain()
    process.stdin.close()

    envelope = await _collect(process, timeout=ctx.remaining_seconds(), ctx=ctx)
    if envelope.get("error") == "task_run_timeout":
        note = getattr(ctx, "note_limit_reached", None)
        if callable(note):
            note("wall_time_seconds")
    _record_artifacts(ctx, envelope)
    return envelope


async def launch_eval_worker(ctx: Any) -> dict[str, Any]:
    """Run ``evaluator.py`` in a parent child, same JSON-RPC socket as ``run.py``."""
    workspace = _eval_workspace(ctx)
    artifacts = ctx.evidence.path(TASK_ARTIFACTS_REL)
    artifacts.mkdir(parents=True, exist_ok=True)
    evaluation = _eval_gold_dir(ctx)
    workspace.mkdir(parents=True, exist_ok=True)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        EVAL_WORKER_MODULE,
        cwd=str(workspace),
        env=_eval_worker_env(ctx, workspace=workspace, artifacts=artifacts, evaluation=evaluation),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert process.stdin is not None
    process.stdin.write(_frame(_eval_launch_message(ctx)))
    await process.stdin.drain()
    return await _serve_eval_worker(process, ctx, timeout=ctx.remaining_seconds())


def _launch_message(ctx: TaskLaunchContext) -> dict[str, Any]:
    references = thaw(ctx.lock.resolved_references)
    return {
        "task_root": str(ctx.task_root),
        "dataset_root": str(ctx.dataset_root),
        "entrypoint": str(references["run_entrypoint"]),
        "params": thaw(ctx.lock.parameters),
        "attempt_id": ctx.attempt_id,
        "trial_id": ctx.trial_id,
        "run_id": ctx.run_id,
    }


def _worker_workspace(ctx: TaskLaunchContext) -> Path:
    """The directory ``run.py`` sees as the workspace.

    Seed is uploaded into the box. When this machine can see that directory
    (local, docker bind-mount), the worker must look there — a parallel empty
    evidence folder is not the workspace. Remote kinds without a shared
    filesystem keep a host-side copy of the seed so ``run.py`` can still read
    instruction files.
    """
    host_path = getattr(ctx.host, "host_path", None)
    if callable(host_path):
        mapped = host_path(WORKSPACE_PATH)
        return Path(str(mapped))
    workspace = ctx.evidence.path("task-workspace")
    seed = ctx.seed_dir
    if seed is not None and seed.is_dir():
        _copy_seed(seed, workspace)
    return workspace


def _copy_seed(source: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        target = dest / path.name
        if path.is_dir():
            shutil.copytree(path, target, dirs_exist_ok=True)
        else:
            shutil.copy2(path, target)


def _eval_workspace(ctx: Any) -> Path:
    """Scoring-host workspace when the parent can see the bind-mount."""
    if named_evaluate_environments(ctx):
        staged = ctx.evidence.path(TASK_ARTIFACTS_REL)
        snapshots = workspace_tree_snapshots(ctx, staged)
        if snapshots:
            return snapshots[0]
        staged.mkdir(parents=True, exist_ok=True)
        return staged
    host = getattr(ctx, "scoring_host", None) or ctx.host
    host_path = getattr(host, "host_path", None)
    if callable(host_path):
        mapped = Path(str(host_path(WORKSPACE_PATH)))
        mapped.mkdir(parents=True, exist_ok=True)
        return mapped
    return _worker_workspace(ctx)


def _eval_gold_dir(ctx: Any) -> Path:
    """Gold on the parent disk. The agent box never received this tree."""
    src = getattr(ctx, "evaluation_src", None)
    if src is not None and Path(src).is_dir():
        return Path(src)
    if named_evaluate_environments(ctx):
        empty = ctx.evidence.path("evaluation")
        empty.mkdir(parents=True, exist_ok=True)
        return empty
    host = getattr(ctx, "scoring_host", None) or ctx.host
    host_path = getattr(host, "host_path", None)
    if callable(host_path):
        mapped = Path(str(host_path(EVALUATION_PATH)))
        mapped.mkdir(parents=True, exist_ok=True)
        return mapped
    empty = ctx.evidence.path("evaluation")
    empty.mkdir(parents=True, exist_ok=True)
    return empty


def _eval_launch_message(ctx: Any) -> dict[str, Any]:
    references = thaw(ctx.lock.resolved_references)
    return {
        "task_root": str(ctx.task_root),
        "dataset_root": str(ctx.dataset_root),
        "entrypoint": str(references.get("evaluation_entrypoint") or "evaluator:evaluate"),
        "parameters": thaw(ctx.lock.parameters),
        "evaluation_inputs": references.get("evaluation_inputs") or [],
        "attempt_id": ctx.attempt_id,
        "trial_id": ctx.trial_id,
        "run_id": ctx.run_id,
    }


def _eval_worker_env(
    ctx: Any,
    *,
    workspace: Path,
    artifacts: Path,
    evaluation: Path,
) -> dict[str, str]:
    env = _worker_env(ctx, workspace=workspace, artifacts=artifacts)
    env["AGEVAL_EVALUATION"] = str(evaluation)
    return env


def _worker_env(ctx: TaskLaunchContext, *, workspace: Path, artifacts: Path) -> dict[str, str]:
    """Least privilege: where to write, whom to call, and nothing else."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p and not p.endswith(".zip")),
        "PYTHONUNBUFFERED": "1",
        "LANG": os.environ.get("LANG", "C"),
        "AGEVAL_ATTEMPT_ID": ctx.attempt_id,
        "AGEVAL_WORKSPACE": str(workspace),
        "AGEVAL_ARTIFACTS": str(artifacts),
    }
    if ctx.agent_service is not None:
        env["AGEVAL_AGENT_SERVICE_SOCK"] = str(ctx.agent_service.socket_path)
    if is_offline_agent():
        env[DEFAULT_OFFLINE_ENV] = "1"
    return env


async def _read_frame(stream: asyncio.StreamReader) -> dict[str, Any]:
    header = await stream.readexactly(4)
    (size,) = struct.unpack("!I", header)
    if size > 8_000_000:
        raise ValueError("eval worker frame too large")
    body = await stream.readexactly(size)
    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("eval worker frame is not an object")
    return parsed


def _remaining_seconds(ctx: Any) -> float | None:
    fn = getattr(ctx, "remaining_seconds", None)
    if not callable(fn):
        return None
    raw = fn()
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def _clamp_timeout_sec(requested: float | None, remaining: float | None) -> float | None:
    if remaining is None:
        return requested
    if remaining <= 0:
        return 0.0
    if requested is None:
        return remaining
    return min(float(requested), remaining)


def _resolve_scoring_env(raw: object) -> dict[str, str]:
    """Only names the evaluator listed; values are parent locators, not literals.

    Accept ``${LOCATOR}`` or a bare locator name (task.yaml cannot use ``${}``).
    No vendor allowlist. Missing locators are omitted; the stage fails on its own.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("exec env must be a mapping of name -> locator")
    out: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key)
        token = str(value).strip()
        if token.startswith("${") and token.endswith("}") and len(token) > 3:
            loc = token[2:-1]
        elif token.isidentifier() or (token.replace("_", "").isalnum() and token.upper() == token):
            loc = token
        else:
            raise ValueError(f"exec env {name} must be a locator, not a literal")
        found = os.environ.get(loc)
        if found:
            out[name] = found
    return out


async def _resolve_named_host(
    ctx: Any,
    name: str,
    recipes: dict[str, dict[str, str]],
    *,
    remaining: float | None,
) -> Any:
    if name not in recipes:
        raise RuntimeError(UNKNOWN_EVALUATE_ENVIRONMENT)
    ensure_host = getattr(ctx, "ensure_named_host", None)
    if callable(ensure_host):
        resolver = cast(Callable[[str], Awaitable[Any]], ensure_host)
        if remaining is not None:
            return await asyncio.wait_for(resolver(name), timeout=max(0.1, remaining))
        return await resolver(name)
    ready = getattr(ctx, "ready_evaluate_names", None) or set()
    started = getattr(ctx, "started_evaluate_names", None) or set()
    hosts = getattr(ctx, "evaluate_hosts", None) or {}
    if name in ready and name in hosts:
        return hosts[name]
    if name in started:
        raise EnvironmentFailure(
            "evaluate_host_not_ready",
            f"scoring environment {name!r} failed to become ready; refusing to reuse it",
        )
    raise RuntimeError(UNKNOWN_EVALUATE_ENVIRONMENT)


async def _handle_eval_exec(ctx: Any, frame: dict[str, Any]) -> dict[str, Any]:
    req_id = frame.get("id")
    name = str(frame.get("environment") or "")
    argv = frame.get("argv")
    if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv):
        return {"op": "exec_result", "id": req_id, "error": "invalid_exec_argv"}
    timeout = frame.get("timeout_sec")
    requested = float(timeout) if isinstance(timeout, int | float) else None
    remaining = _remaining_seconds(ctx)
    if remaining is not None and remaining <= 0:
        return {"op": "exec_result", "id": req_id, "error": EVALUATE_TIMEOUT}
    try:
        recipes = named_evaluate_environments(ctx)
        if recipes:
            host = await _resolve_named_host(ctx, name, recipes, remaining=remaining)
        else:
            # No named map: exec the singular scoring host (run box, or isolated one).
            host = getattr(ctx, "scoring_host", None)
            if host is None:
                return {
                    "op": "exec_result",
                    "id": req_id,
                    "error": UNKNOWN_EVALUATE_ENVIRONMENT,
                }
        leftover = _remaining_seconds(ctx)
        if leftover is not None and leftover <= 0:
            return {"op": "exec_result", "id": req_id, "error": EVALUATE_TIMEOUT}
        timeout_sec = _clamp_timeout_sec(requested, leftover if leftover is not None else remaining)
        env = _resolve_scoring_env(frame.get("env"))
        result = await host.exec(argv, timeout_sec=timeout_sec, env=env or None)
    except TimeoutError:
        return {"op": "exec_result", "id": req_id, "error": EVALUATE_TIMEOUT}
    except Exception as exc:  # noqa: BLE001 — worker gets one error, no retry
        message = str(exc)
        if message == UNKNOWN_EVALUATE_ENVIRONMENT or UNKNOWN_EVALUATE_ENVIRONMENT in message:
            error = UNKNOWN_EVALUATE_ENVIRONMENT
        else:
            error = message or type(exc).__name__
        return {"op": "exec_result", "id": req_id, "error": error}
    record = getattr(ctx, "record_fact", None)
    if callable(record):
        record("evaluate_exec", {"name": name, "exit_code": int(result.exit_code)})
    return {
        "op": "exec_result",
        "id": req_id,
        "exit_code": int(result.exit_code),
        "stdout": str(result.stdout or ""),
        "stderr": str(result.stderr or ""),
        "truncated": bool(getattr(result, "truncated", False)),
    }


def _attach_stderr(envelope: dict[str, Any], stderr: bytes) -> None:
    tail = stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL_BYTES:]
    if not tail:
        return
    existing = str(envelope.get("stderr") or "")
    envelope["stderr"] = (existing + tail)[-_STDERR_TAIL_BYTES:] if existing else tail


def _kill_process_group(process: asyncio.subprocess.Process) -> None:
    """Terminate the worker and any child processes in its process group."""
    pid = process.pid
    if isinstance(pid, int) and pid > 0 and pid != os.getpid():
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        else:
            return
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()


async def _drain_stderr_tail(stream: asyncio.StreamReader, tail: bytearray) -> bytes:
    """Keep the last diagnostic bytes so a chatty evaluator cannot fill the pipe."""
    while True:
        piece = await stream.read(65536)
        if not piece:
            return bytes(tail)
        tail.extend(piece)
        if len(tail) > _STDERR_TAIL_BYTES:
            del tail[: len(tail) - _STDERR_TAIL_BYTES]


async def _finish_drain(
    drain: asyncio.Task[bytes] | None,
    tail: bytearray,
    *,
    timeout: float | None = None,
) -> bytes:
    if drain is None:
        return b""
    limit = _STDERR_DRAIN_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        return await asyncio.wait_for(drain, timeout=limit)
    except TimeoutError:
        if not drain.done():
            drain.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await drain
        return bytes(tail)


async def _serve_eval_worker(
    process: asyncio.subprocess.Process,
    ctx: Any,
    *,
    timeout: float | None,
) -> dict[str, Any]:
    """Launch stays open: worker may exec, then send the verdict envelope."""
    assert process.stdin is not None
    assert process.stdout is not None
    stderr_tail = bytearray()
    drain = (
        asyncio.create_task(_drain_stderr_tail(process.stderr, stderr_tail))
        if process.stderr is not None
        else None
    )
    started = time.monotonic()
    read_task: asyncio.Future[Any] | None = None
    try:
        while True:
            read_task = asyncio.ensure_future(_read_frame(process.stdout))
            try:
                frame = await _await_until_phase_clock(
                    read_task, ctx=ctx, timeout=timeout, started=started
                )
            except TimeoutError:
                if not read_task.done():
                    read_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await read_task
                _kill_process_group(process)
                await process.wait()
                envelope: dict[str, Any] = {
                    "ok": False,
                    "error": EVALUATE_TIMEOUT,
                    "exit_code": process.returncode,
                }
                _attach_stderr(envelope, await _finish_drain(drain, stderr_tail))
                return envelope
            except asyncio.IncompleteReadError:
                _kill_process_group(process)
                await process.wait()
                envelope = {
                    "ok": False,
                    "error": "task_worker_no_result",
                    "exit_code": process.returncode,
                }
                _attach_stderr(envelope, await _finish_drain(drain, stderr_tail))
                return envelope
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                _kill_process_group(process)
                await process.wait()
                envelope = {
                    "ok": False,
                    "error": "task_worker_unreadable_result",
                    "exit_code": process.returncode,
                }
                _attach_stderr(envelope, await _finish_drain(drain, stderr_tail))
                return envelope
            if frame.get("op") == "exec":
                reply = await _handle_eval_exec(ctx, frame)
                process.stdin.write(_frame(reply))
                await process.stdin.drain()
                continue
            process.stdin.close()
            await process.wait()
            frame["exit_code"] = process.returncode
            _attach_stderr(frame, await _finish_drain(drain, stderr_tail))
            return frame
    except BaseException:
        if read_task is not None and not read_task.done():
            read_task.cancel()
            with contextlib.suppress(BaseException):
                await read_task
        _kill_process_group(process)
        with contextlib.suppress(BaseException):
            await process.wait()
        if drain is not None and not drain.done():
            drain.cancel()
            with contextlib.suppress(BaseException):
                await drain
        raise


def _clock_left(ctx: Any, *, timeout: float | None, started: float) -> float | None:
    """Seconds left to wait. A live ``remaining_seconds`` wins over the captured timeout.

    ``None`` from that method means the phase is unbounded. A missing method falls
    back to the timeout captured when the worker was launched.
    """
    fn = getattr(ctx, "remaining_seconds", None) if ctx is not None else None
    if callable(fn):
        raw = fn()
        if raw is None:
            return None
        if not isinstance(raw, bool) and isinstance(raw, int | float):
            return max(0.0, float(raw))
    if timeout is None:
        return None
    return max(0.0, float(timeout) - (time.monotonic() - started))


async def _await_until_phase_clock(
    task: asyncio.Future[Any],
    *,
    ctx: Any,
    timeout: float | None,
    started: float,
) -> Any:
    """Wait for ``task``, re-reading the phase clock so a stall can extend it."""
    while True:
        left = _clock_left(ctx, timeout=timeout, started=started)
        if left is not None and left <= 0:
            raise TimeoutError
        slice_s = (
            _PHASE_CLOCK_POLL_SECONDS if left is None else min(_PHASE_CLOCK_POLL_SECONDS, left)
        )
        if slice_s <= 0:
            raise TimeoutError
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=slice_s)
        except TimeoutError:
            continue


async def _collect(
    process: asyncio.subprocess.Process,
    *,
    timeout: float | None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Read the envelope, keep the stderr tail, and reap the child."""
    assert process.stdout is not None
    started = time.monotonic()
    task = asyncio.ensure_future(process.communicate())
    try:
        stdout, stderr = await _await_until_phase_clock(
            task, ctx=ctx, timeout=timeout, started=started
        )
    except TimeoutError:
        _kill_process_group(process)
        with contextlib.suppress(ProcessLookupError):
            await process.wait()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return {"ok": False, "error": "task_run_timeout", "exit_code": process.returncode}
    except BaseException:
        _kill_process_group(process)
        with contextlib.suppress(BaseException):
            await process.wait()
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        raise

    envelope = _parse(stdout)
    envelope["exit_code"] = process.returncode
    tail = stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL_BYTES:]
    if tail:
        envelope["stderr"] = tail
    return envelope


def _parse(stdout: bytes) -> dict[str, Any]:
    if len(stdout) < 4:
        return {"ok": False, "error": "task_worker_no_result"}
    (size,) = struct.unpack("!I", stdout[:4])
    body = stdout[4 : 4 + size]
    if len(body) < size:
        return {"ok": False, "error": "task_worker_truncated_result"}
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "error": "task_worker_unreadable_result"}
    return parsed if isinstance(parsed, dict) else {"ok": False, "error": "task_worker_bad_result"}


def _record_artifacts(ctx: TaskLaunchContext, envelope: dict[str, Any]) -> None:
    """Keep artifact names in evidence; the bytes stay where they were written."""
    published = envelope.get("published")
    if not isinstance(published, dict):
        return
    names = {str(key): os.path.basename(str(value)) for key, value in published.items()}
    envelope["published"] = names
    ctx.record_fact("artifacts_published", {"ids": sorted(names)})


def _frame(obj: dict[str, Any]) -> bytes:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return struct.pack("!I", len(raw)) + raw
