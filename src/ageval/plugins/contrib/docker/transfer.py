"""Host/container file transfer, bind-mount permissions, and tar/cp fallbacks.

Files under ``/attempt`` are copied from the bind mount. When that copy cannot
read a root-owned private file, download clears the destination and replaces it
from one ``docker cp`` tar stream without chmodding the bind source. Upload
keeps the host copy and falls back to ``docker cp`` only for permission
failures. ``ensure_attempt_dirs`` creates directories on the bind mount as the
host user. Other absolute paths use ``docker cp``; compose services use
``docker compose cp``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import stat
import subprocess
import tarfile
import threading
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Protocol

from ageval.environments.protocol import (
    ARTIFACTS_PATH,
    EVALUATION_PATH,
    HOME_PATH,
    WORKSPACE_PATH,
    EnvironmentFailure,
    ExecResult,
)
from ageval.evidence.redaction import redact_text
from ageval.plugins.contrib.docker.compose import ComposeManager, DockerCli, RunDockerFn

BOX_ROOT = "/attempt"
CP_TIMEOUT_SEC = 600.0

_ALIGN_APP_SCRIPT = """
set -eu
ws=/attempt/workspace
if [ -d /app ] && [ ! -L /app ]; then
  tar -C /app -cf - . | tar -C "$ws" -xf -
  rm -rf /app
  ln -s "$ws" /app
elif [ ! -e /app ]; then
  ln -s "$ws" /app
elif [ ! -L /app ]; then
  echo "app is not a directory or symlink" >&2
  exit 1
fi
a=$(cd /app && pwd -P)
b=$(cd "$ws" && pwd -P)
[ "$a" = "$b" ]
"""


class ExecFn(Protocol):
    """Run one command in the Attempt box or a compose sidecar."""

    async def __call__(
        self,
        command: Sequence[str],
        *,
        timeout_sec: float | None = None,
        service: str | None = None,
    ) -> ExecResult: ...


def _is_box_path(raw: str | None) -> bool:
    text = str(raw or "").strip()
    return text == BOX_ROOT or text.startswith(f"{BOX_ROOT}/")


def host_path(root: Path, box_path: str) -> Path:
    """Resolve an in-box ``/attempt/...`` path onto the host bind-mount root."""
    text = str(box_path or "").strip()
    if not _is_box_path(text):
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"box paths must start with {BOX_ROOT}/: {box_path!r}",
        )
    rel = text[len(BOX_ROOT) :].lstrip("/")
    if ".." in Path(rel).parts:
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"box path escapes the work root: {box_path!r}",
        )
    return (root / rel) if rel else root


def absolute_container_path(raw: str) -> str:
    """Validate and normalize an absolute POSIX path inside a container."""
    text = str(raw or "").strip()
    if not text.startswith("/") or "\\" in text:
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"container path must be absolute: {raw!r}",
        )
    pure = PurePosixPath(text)
    if any(part in {".", ".."} for part in pure.parts):
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"container path escapes its root: {raw!r}",
        )
    normalized = pure.as_posix()
    if normalized != "/":
        normalized = normalized.rstrip("/")
    return normalized


def prepare_work_root(root: Path) -> None:
    """Create the in-box bind layout, writable by the box's non-root user."""
    root.mkdir(parents=True, exist_ok=True)
    make_box_writable(root)
    for path in (WORKSPACE_PATH, HOME_PATH, ARTIFACTS_PATH):
        directory = host_path(root, path)
        directory.mkdir(parents=True, exist_ok=True)
        make_box_writable(directory)
    # Gold arrives in the evaluate phase; nothing creates it before that.
    assert not host_path(root, EVALUATION_PATH).exists()


def ensure_attempt_dirs(root: Path, paths: Sequence[str]) -> None:
    """Create directories under ``/attempt`` as the host user.

    Every path is checked before any directory is created. ``..``, a path
    outside this attempt, and a symlink on the chain are rejected. Each
    directory on a requested chain is mode ``0777`` when this process can
    chmod it. Files and directories off that chain are left unchanged.
    """
    if isinstance(paths, str | bytes):
        raise EnvironmentFailure(
            "environment_path_invalid",
            "attempt directories must be a sequence of box paths",
        )
    targets = [host_path(root, raw) for raw in paths]
    for target in targets:
        _probe_attempt_dir(root, target)
    for target in targets:
        _make_attempt_dir(root, target)


def make_box_writable(path: Path) -> None:
    """Bind-mounted ``/attempt`` is host-owned; chmod so the box uid can write it."""
    with contextlib.suppress(OSError):
        path.chmod(0o777 if path.is_dir() else 0o666)
    if path.is_dir():
        for child in path.rglob("*"):
            with contextlib.suppress(OSError):
                child.chmod(0o777 if child.is_dir() else 0o666)


def copy_bind_tree(src: Path, dest: Path) -> None:
    """Copy a docker bind tree onto evidence without following in-box symlinks.

    Workspace venv links point at in-box interpreters. Following them on the
    host raises and aborts harvest (run ERROR). Copy the symlink node.
    """
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest, dirs_exist_ok=True, symlinks=True)


def rmtree_force(path: Path) -> None:
    """Delete ``path``. chmod retries stay inside this tree, never a source mount."""
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    if not path.exists():
        return
    if not path.is_dir():
        _chmod_user_writable(path)
        path.unlink()
        return

    root = path

    def onexc(func: Callable[[str], object], failed: str, exc: BaseException) -> None:
        if not isinstance(exc, PermissionError):
            raise exc
        failed_path = Path(failed)
        if not failed_path.is_symlink():
            _chmod_user_writable(failed_path)
        parent = failed_path.parent
        if _is_under(root, parent):
            _chmod_user_writable(parent)
        func(failed)

    shutil.rmtree(path, onexc=onexc)


async def restore_workspace_host_writable(exec_fn: ExecFn) -> None:
    """Make workspace and home bind dirs host-writable after root ``setup.sh``.

    ``environment/setup.sh`` runs as root and may chown ``/attempt/workspace``
    or subdirectories to the box uid (mode 0755), blocking host-side seed
    copies. ``home`` is chmod'd and chown'd back to the host uid so recovery
    checkpoint restores can ``os.chmod`` files inside ``home/.cache``.
    Best-effort: a non-root box user cannot chmod/chown, but then the dirs are
    host-owned already.
    """
    with contextlib.suppress(Exception):
        await exec_fn(["chmod", "0777", BOX_ROOT], timeout_sec=30.0)
        await exec_fn(["chmod", "-R", "a+rwX", WORKSPACE_PATH], timeout_sec=120.0)
        await exec_fn(["chmod", "-R", "a+rwX", HOME_PATH], timeout_sec=120.0)
        uid, gid = os.getuid(), os.getgid()
        await exec_fn(["chown", "-R", f"{uid}:{gid}", HOME_PATH], timeout_sec=120.0)


def align_workspace_app(container: str, *, docker_cli: DockerCli) -> None:
    """Make ``/app`` the same directory as ``/attempt/workspace``.

    Failure removes *container* and raises ``EnvironmentFailure("harbor_app_alignment", ...)``.
    """
    result = docker_cli("exec", "-u", "0", container, "sh", "-c", _ALIGN_APP_SCRIPT)
    if result.returncode != 0:
        docker_cli("rm", "-f", container, timeout=120.0)
        detail = (result.stderr or result.stdout or "").strip()[-300:]
        raise EnvironmentFailure(
            "harbor_app_alignment",
            f"/app is not aligned with /attempt/workspace: {detail}",
        )


class DockerTransfer:
    """Owns upload/download over bind mounts, ``docker cp``, tar fallback, and compose cp."""

    def __init__(
        self,
        *,
        root: Path,
        compose: ComposeManager,
        run_docker: RunDockerFn,
        exec_in_box: ExecFn,
        cli_env: Callable[[], dict[str, str]],
    ) -> None:
        self._root = root
        self._compose = compose
        self._run_docker = run_docker
        self._exec_in_box = exec_in_box
        self._cli_env = cli_env

    async def upload(
        self,
        source: Path,
        dest: str,
        *,
        container: str,
        service: str | None = None,
    ) -> None:
        """Copy into the box. ``/attempt`` stays on the bind mount unless permission fails."""
        if service is None and _is_box_path(dest):
            src = Path(source).expanduser()
            if not src.exists():
                raise EnvironmentFailure(
                    "environment_upload_missing",
                    f"upload source does not exist: {source}",
                )
            target = host_path(self._root, dest)
            try:
                _copy_onto_bind(src, target)
            except PermissionError:
                await self.cp_into(src, dest, container=container, service=None)
                return
            except shutil.Error as exc:
                if not _shutil_error_is_only_permission(exc):
                    raise
                await self.cp_into(src, dest, container=container, service=None)
                return
            make_box_writable(target)
            return
        await self.cp_into(Path(source), dest, container=container, service=service)

    async def download(
        self,
        source: str,
        dest: Path,
        *,
        container: str,
        service: str | None = None,
    ) -> None:
        """Copy out of the box via bind mount (with tar fallback) or ``docker cp``."""
        if service is None and _is_box_path(source):
            await self.download_bind(source, Path(dest), container=container)
            return
        await self.cp_out(source, Path(dest), container=container, service=service)

    async def download_bind(self, source: str, dest: Path, *, container: str) -> None:
        """Copy a ``/attempt`` path off the bind mount, falling back to tar stream on EACCES."""
        src = host_path(self._root, source)
        target = dest.expanduser()
        try:
            if not src.exists():
                raise EnvironmentFailure(
                    "environment_download_missing",
                    f"download source does not exist in box: {source}",
                )
            if src.is_dir():
                copy_bind_tree(src, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
        except (PermissionError, shutil.Error):
            try:
                rmtree_force(target)
            except OSError as exc:
                raise EnvironmentFailure(
                    "environment_collect_missing",
                    f"collect copy could not clear {target}: {exc}",
                ) from exc
            await self.download_bind_via_tar(source, target, container=container)

    async def download_bind_via_tar(self, source: str, dest: Path, *, container: str) -> None:
        """Replace ``dest`` with a fresh ``docker cp`` extract. Never merges."""
        remote = absolute_container_path(source)
        ref = f"{container}:{remote}"
        parent = dest.parent
        parent.mkdir(parents=True, exist_ok=True)
        scratch = parent / f".ageval-cp-{uuid.uuid4().hex}"
        scratch.mkdir()
        holder: list[subprocess.Popen[bytes]] = []
        try:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._extract_docker_cp_tar, ref, scratch, holder),
                    timeout=CP_TIMEOUT_SEC,
                )
            except TimeoutError as exc:
                _kill_cp(holder)
                raise EnvironmentFailure(
                    "environment_collect_missing",
                    f"collect copy timed out for {remote}",
                ) from exc
            extracted = _sole_tar_entry(scratch, remote)
            rmtree_force(dest)
            os.replace(extracted, dest)
        finally:
            rmtree_force(scratch)

    async def cp_out(
        self,
        source: str,
        dest: Path,
        *,
        container: str,
        service: str | None,
    ) -> None:
        remote = absolute_container_path(source)
        if service is not None:
            self._compose.validate_service(service)
        target = dest.expanduser()
        if target.exists():
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        result = await self._run_docker(
            self._cp_argv(
                self._remote_ref(remote, container=container, service=service),
                str(target),
                service=service,
            ),
            timeout_sec=CP_TIMEOUT_SEC,
        )
        if result.exit_code != 0 or not target.exists():
            tail = redact_text(result.stderr or "")[-300:]
            raise EnvironmentFailure(
                "environment_collect_missing",
                f"collect copy failed for {remote} exit {result.exit_code}: {tail}",
            )

    async def cp_into(
        self,
        source: Path,
        dest: str,
        *,
        container: str,
        service: str | None,
    ) -> None:
        src = source.expanduser()
        if not src.exists():
            raise EnvironmentFailure(
                "environment_upload_missing",
                f"upload source does not exist: {source}",
            )
        remote = absolute_container_path(dest)
        if service is not None:
            self._compose.validate_service(service)
        if src.is_dir():
            removed = await self._exec_in_box(
                ["rm", "-rf", remote],
                timeout_sec=60,
                service=service,
            )
            if not removed.ok:
                tail = redact_text(removed.stderr or "")[-300:]
                raise EnvironmentFailure(
                    "environment_collect_failed",
                    f"collect copy failed for {remote} exit {removed.exit_code}: {tail}",
                )
        parent = str(PurePosixPath(remote).parent)
        if parent not in {"/", "."}:
            made = await self._exec_in_box(
                ["mkdir", "-p", parent],
                timeout_sec=30,
                service=service,
            )
            if not made.ok:
                tail = redact_text(made.stderr or "")[-300:]
                raise EnvironmentFailure(
                    "environment_collect_failed",
                    f"collect copy failed for {remote} exit {made.exit_code}: {tail}",
                )
        result = await self._run_docker(
            self._cp_argv(
                str(src),
                self._remote_ref(remote, container=container, service=service),
                service=service,
            ),
            timeout_sec=CP_TIMEOUT_SEC,
        )
        if result.exit_code != 0:
            tail = redact_text(result.stderr or "")[-300:]
            raise EnvironmentFailure(
                "environment_collect_failed",
                f"collect copy failed for {remote} exit {result.exit_code}: {tail}",
            )

    def _extract_docker_cp_tar(
        self,
        ref: str,
        scratch: Path,
        holder: list[subprocess.Popen[bytes]],
    ) -> None:
        proc = subprocess.Popen(  # noqa: S603 — docker cp argv is built in this method
            ["docker", "cp", ref, "-"],
            env=self._cli_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        holder.append(proc)
        assert proc.stdout is not None
        assert proc.stderr is not None
        stderr_parts: list[bytes] = []

        def _drain() -> None:
            assert proc.stderr is not None
            stderr_parts.append(proc.stderr.read())

        drain = threading.Thread(target=_drain)
        drain.start()
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                archive.extractall(scratch, filter=_bind_cp_filter)
        except (tarfile.TarError, OSError) as exc:
            if proc.poll() is None:
                proc.kill()
            drain.join(timeout=30)
            proc.wait(timeout=30)
            detail = redact_text(_stderr_text(stderr_parts))[-300:]
            raise EnvironmentFailure(
                "environment_collect_missing",
                f"collect copy failed for {ref}: {detail or exc}",
            ) from exc
        drain.join(timeout=30)
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=5)
            raise EnvironmentFailure(
                "environment_collect_missing",
                f"collect copy timed out for {ref}",
            ) from exc
        if code != 0:
            detail = redact_text(_stderr_text(stderr_parts))[-300:]
            raise EnvironmentFailure(
                "environment_collect_missing",
                f"collect copy failed for {ref} exit {code}: {detail}",
            )

    def _remote_ref(self, remote: str, *, container: str, service: str | None) -> str:
        if service is None:
            return f"{container}:{remote}"
        return self._compose.remote_ref(remote, service=service)

    def _cp_argv(self, src: str, dst: str, *, service: str | None) -> list[str]:
        if service is None:
            return ["cp", src, dst]
        return self._compose.cp_argv(src, dst, service=service)


def _probe_attempt_dir(root: Path, target: Path) -> None:
    """Reject a symlink or a non-directory before ``_make_attempt_dir`` runs."""
    current = root
    info = _lstat_existing(current)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"attempt root is not a directory: {current}",
        )
    for part in target.relative_to(root).parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode):
            raise EnvironmentFailure(
                "environment_path_invalid",
                f"refusing to follow a symlink in the attempt tree: {current}",
            )
        if not stat.S_ISDIR(info.st_mode):
            raise EnvironmentFailure(
                "environment_path_invalid",
                f"attempt path is not a directory: {current}",
            )


def _make_attempt_dir(root: Path, target: Path) -> None:
    current = root
    _chmod_attempt_dir(current)
    for part in target.relative_to(root).parts:
        current = current / part
        try:
            current.mkdir()
        except FileExistsError:
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise EnvironmentFailure(
                    "environment_path_invalid",
                    f"attempt path is not a directory: {current}",
                ) from None
        _chmod_attempt_dir(current)


def _copy_onto_bind(src: Path, target: Path) -> None:
    """Host-side copy onto the bind mount. Permission errors propagate."""
    if src.is_dir():
        if target.exists():
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_bind_tree(src, target)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


def _reason_is_permission(reason: object) -> bool:
    if isinstance(reason, PermissionError):
        return True
    text = reason if isinstance(reason, str) else str(reason)
    lowered = text.lower()
    return "permission denied" in lowered or "operation not permitted" in lowered


def _shutil_error_is_only_permission(exc: shutil.Error) -> bool:
    """True only when every ``copytree`` reason is a permission failure."""
    reasons = exc.args[0] if exc.args else None
    if not isinstance(reasons, list) or not reasons:
        return False
    for item in reasons:
        if not isinstance(item, tuple) or len(item) < 3:
            return False
        if not _reason_is_permission(item[2]):
            return False
    return True


def _lstat_existing(path: Path) -> os.stat_result:
    try:
        return path.lstat()
    except FileNotFoundError as exc:
        raise EnvironmentFailure(
            "environment_path_invalid",
            f"attempt path does not exist: {path}",
        ) from exc


def _chmod_attempt_dir(path: Path) -> None:
    """Mode ``0777`` on this directory. Children off the chain stay as they are."""
    with contextlib.suppress(PermissionError):
        path.chmod(0o777)


def _chmod_user_writable(path: Path) -> None:
    info = path.lstat()
    mode = stat.S_IMODE(info.st_mode) | stat.S_IRUSR | stat.S_IWUSR
    if stat.S_ISDIR(info.st_mode):
        mode |= stat.S_IXUSR
    os.chmod(path, mode)


def _is_under(root: Path, path: Path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(os.path.abspath(root))
    except ValueError:
        return False
    return True


def _kill_cp(holder: list[subprocess.Popen[bytes]]) -> None:
    for proc in holder:
        if proc.poll() is None:
            proc.kill()


def _stderr_text(parts: list[bytes]) -> str:
    return b"".join(parts).decode("utf-8", errors="replace")


def _sole_tar_entry(scratch: Path, remote: str) -> Path:
    entries = list(scratch.iterdir())
    if len(entries) != 1:
        shown = ", ".join(sorted(entry.name for entry in entries)) or "empty"
        raise EnvironmentFailure(
            "environment_collect_missing",
            f"collect copy of {remote} produced {len(entries)} top-level entries: {shown}",
        )
    return entries[0]


def _bind_cp_filter(member: tarfile.TarInfo, dest_path: str) -> tarfile.TarInfo:
    """Reject archive paths that escape the scratch dir while keeping symlinks."""
    del dest_path
    pure = PurePosixPath(member.name)
    if pure.is_absolute() or not pure.parts or ".." in pure.parts:
        raise tarfile.FilterError(member.name)
    if member.islnk():
        link = PurePosixPath(member.linkname)
        if link.is_absolute() or ".." in link.parts:
            raise tarfile.FilterError(member.linkname)
    if member.isdev() or member.isfifo():
        raise tarfile.FilterError(member.name)
    return member


__all__ = [
    "BOX_ROOT",
    "CP_TIMEOUT_SEC",
    "DockerTransfer",
    "ExecFn",
    "absolute_container_path",
    "align_workspace_app",
    "copy_bind_tree",
    "ensure_attempt_dirs",
    "host_path",
    "make_box_writable",
    "prepare_work_root",
    "restore_workspace_host_writable",
    "rmtree_force",
]
