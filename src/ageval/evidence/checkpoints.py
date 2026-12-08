"""Content-addressed workspace, home, and artifacts checkpoints.

``local`` and ``docker`` scan the host bind root. Remote kinds upload a delta
into the same layout. A file or directory the host process cannot list, stat,
or read is omitted: it is absent from the manifest, and capture does not change
its mode or owner. That snapshot is not a complete copy of private files.
Other I/O errors still abort the capture. After ``result.json`` and
``trajectory.jsonl`` both exist, the recovery bundle (``checkpoints/`` and
``activity.jsonl``) is removed unless the run asked to keep recovery state.
``<attempt>/state`` follows workspace retention, not that flag.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from ageval.config.errors import ERROR_INVALID_FORMAT, ConfigError
from ageval.evidence.store import ACTIVITY_LOG_REL, CHECKPOINTS_DIR_REL, REPLAY_INPUT_REL

CHECKPOINT_FORMAT = "ageval.checkpoint/1"


def _invalid(message: str) -> NoReturn:
    raise ValueError(message)


def _bad_type(message: str) -> NoReturn:
    raise TypeError(message)


_ROOTS = ("workspace", "home", "artifacts")

# Credential files copied by keyless auth. Never enter ``blobs/``.
DEFAULT_EXCLUDED_RELS = frozenset(
    {
        "home/.codex/auth.json",
        "home/.claude/.credentials.json",
        "home/.pi/agent/auth.json",
        "home/.local/share/opencode/auth.json",
        "home/.grok/auth.json",
    }
)


def exclude_keyless_rels(home_rels: Iterable[str]) -> frozenset[str]:
    """Map ``keyless_auth_paths`` (home-relative) onto checkpoint rel paths."""
    out = set(DEFAULT_EXCLUDED_RELS)
    for rel in home_rels:
        text = str(rel).strip().lstrip("/")
        if text:
            out.add(f"home/{text}")
    return frozenset(out)


def prune_checkpoints(attempt_dir: Path) -> None:
    """Remove the checkpoint store after the Attempt is settled."""
    root = attempt_dir / CHECKPOINTS_DIR_REL
    if root.is_dir():
        shutil.rmtree(root)


def prune_activity_log(attempt_dir: Path) -> None:
    """Remove ``activity.jsonl`` after the display trajectory is sealed."""
    path = attempt_dir / ACTIVITY_LOG_REL
    if path.is_file():
        path.unlink()


def prune_replay_input(attempt_dir: Path) -> None:
    """Remove the replay input manifest with the recovery bundle."""
    path = attempt_dir / REPLAY_INPUT_REL
    if path.is_file():
        path.unlink()


def prune_recovery_bundle(attempt_dir: Path) -> None:
    """Remove checkpoints, ``activity.jsonl``, and ``replay-input.json`` together.

    Unsealed Attempts keep the bundle so ``--resume`` can continue. Call this
    only after ``result.json`` and ``trajectory.jsonl`` exist, and only when
    recovery state is not retained.
    """
    prune_checkpoints(attempt_dir)
    prune_activity_log(attempt_dir)
    prune_replay_input(attempt_dir)


def prune_recovery_state(attempt_dir: Path) -> None:
    """Remove ``<attempt>/state`` once the Attempt is settled.

    This directory is environment probe state, not the fork bundle.
    ``local`` and ``docker`` also delete it in ``stop(delete=True)``.
    Remote kinds leave the host copy beside ``box/`` until seal.
    ``--keep-workspace`` retains it; ``--keep-recovery-state`` does not.
    """
    root = attempt_dir / "state"
    if root.is_dir():
        shutil.rmtree(root)


class CheckpointStore:
    """Incremental snapshots of one Attempt box."""

    def __init__(
        self,
        attempt_dir: Path,
        box_dir: Path,
        *,
        exclude: Iterable[str] = (),
        sentinels: Iterable[str] = (),
    ) -> None:
        self.attempt_dir = attempt_dir
        self.box_dir = box_dir
        self.root = attempt_dir / CHECKPOINTS_DIR_REL
        self.exclude = set(DEFAULT_EXCLUDED_RELS)
        self.exclude.update(str(item) for item in exclude if str(item).strip())
        self.sentinels = tuple(item for item in sentinels if item)
        self.redaction_notes: list[str] = []
        self._cache: dict[str, tuple[int, int, str]] = {}

    def capture(self, seq: int) -> Path:
        """Write ``seq_<NNNNNN>.json`` and any new blobs. Return the manifest path.

        Permission-denied entries are left out of this manifest. They are not
        stored as empty placeholders, and their mode and owner on the bind
        source stay as the agent wrote them. A file that disappears between
        the walk and the read is also omitted. Any other I/O error aborts.
        """
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            _invalid(f"checkpoint seq must be a positive int, got {seq!r}")
        self.redaction_notes = []
        entries: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for rel, path in _iter_files(self.box_dir):
            if rel in self.exclude or _excluded(rel, self.exclude):
                continue
            try:
                payload = self._checkpoint_bytes(rel, path)
                if payload is None:
                    continue
                info = path.stat()
            except FileNotFoundError:
                # The agent can delete a home file (sqlite sidecars, staging
                # dirs) between the walk and the read. It is not part of this seq.
                continue
            except PermissionError:
                # Root in the container can leave 0600 files on the bind mount.
                # Omitting them keeps the rest of the attempt. Do not chmod.
                continue
            seen.add(rel)
            cached = self._cache.get(rel)
            if cached is not None and cached[0] == info.st_mtime_ns and cached[1] == info.st_size:
                digest = cached[2]
            else:
                digest = hashlib.sha256(payload).hexdigest()
                self._cache[rel] = (info.st_mtime_ns, info.st_size, digest)
                _write_blob_bytes(self.root, digest, payload)
            entries[rel] = {
                "kind": "file",
                "mode": info.st_mode & 0o777,
                "size": len(payload),
                "mtime_ns": info.st_mtime_ns,
                "sha256": digest,
            }
        self._cache = {key: value for key, value in self._cache.items() if key in seen}
        manifest = {
            "format": CHECKPOINT_FORMAT,
            "seq": seq,
            "created_at": _utc_now(),
            "entries": dict(sorted(entries.items())),
        }
        path = self.manifest_path(seq)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, manifest)
        return path

    def _checkpoint_bytes(self, rel: str, path: Path) -> bytes | None:
        """Bytes to store. Home text is redacted. A secret in a binary home file is omitted."""
        raw = path.read_bytes()
        if not rel.startswith("home/"):
            return raw
        if _looks_binary(raw):
            if _binary_has_secret(raw, self.sentinels):
                self.redaction_notes.append(rel)
                return None
            return raw
        text = raw.decode("utf-8")
        from ageval.evidence.redaction import redact_text

        cleaned = redact_text(text, extra_sentinels=self.sentinels)
        return cleaned.encode("utf-8")

    def manifest_path(self, seq: int) -> Path:
        return self.root / f"seq_{seq:06d}.json"

    def restore(self, seq: int, *, dest: Path | None = None) -> None:
        """Make ``dest`` (default: the capture box) match manifest ``seq``."""
        path = self.manifest_path(seq)
        manifest = _read_manifest(path)
        if manifest.get("seq") != seq:
            _invalid(f"checkpoint {path.name} seq is {manifest.get('seq')}, expected {seq}")
        entries = manifest.get("entries")
        if not isinstance(entries, dict):
            _bad_type(f"checkpoint {path.name} entries must be an object")
        target = dest if dest is not None else self.box_dir
        wanted: set[str] = set()
        for rel, meta in entries.items():
            if not isinstance(rel, str) or not isinstance(meta, dict):
                _invalid(f"checkpoint entry {rel!r} is invalid")
            if _excluded(rel, self.exclude) or rel in self.exclude:
                continue
            digest = meta.get("sha256")
            if not isinstance(digest, str) or len(digest) != 64:
                _invalid(f"checkpoint entry {rel} has no sha256")
            blob = self.root / "blobs" / digest[:2] / digest
            if not blob.is_file():
                _invalid(f"checkpoint blob missing for {rel}")
            dest_path = _safe_rel(target, rel)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(blob, dest_path)
            mode = meta.get("mode")
            if isinstance(mode, int) and not isinstance(mode, bool):
                # A restored file may be owned by the box (root), and a non-owner
                # host user cannot chmod it. The bytes are already in place and
                # the box runs as root, so mode/mtime are best-effort.
                with contextlib.suppress(OSError):
                    os.chmod(dest_path, mode & 0o777)
            mtime = meta.get("mtime_ns")
            if isinstance(mtime, int) and not isinstance(mtime, bool):
                with contextlib.suppress(OSError):
                    os.utime(dest_path, ns=(mtime, mtime))
            wanted.add(rel)
        for rel, path_on_disk in _iter_files(target):
            if rel in wanted or rel in self.exclude or _excluded(rel, self.exclude):
                continue
            path_on_disk.unlink()
        _prune_empty_dirs(target)


def _utc_now() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _excluded(rel: str, exclude: set[str]) -> bool:
    return rel in exclude


def _on_walk_error(error: OSError) -> None:
    """Skip a directory the host cannot list. Any other I/O error aborts."""
    if isinstance(error, (PermissionError, FileNotFoundError)):
        return
    raise error


def _lstat_kind(path: Path) -> os.stat_result | None:
    """Stat one entry without following links.

    ``None`` means the entry vanished or the host cannot stat it, so the
    caller omits it. Other ``OSError`` values propagate. ``Path.is_file``
    swallows every ``OSError``, which would hide a non-permission failure.
    """
    try:
        return path.lstat()
    except (PermissionError, FileNotFoundError):
        return None


def _iter_files(box: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for prefix in _ROOTS:
        base = box / prefix
        info = _lstat_kind(base)
        if info is None or not stat.S_ISDIR(info.st_mode):
            continue
        for dirpath, dirnames, filenames in os.walk(
            base, followlinks=False, onerror=_on_walk_error
        ):
            current = Path(dirpath)
            kept: list[str] = []
            for name in sorted(dirnames):
                child = _lstat_kind(current / name)
                if child is not None and stat.S_ISDIR(child.st_mode):
                    kept.append(name)
            dirnames[:] = kept
            for name in sorted(filenames):
                path = current / name
                child = _lstat_kind(path)
                if child is None or not stat.S_ISREG(child.st_mode):
                    continue
                rel = f"{prefix}/{path.relative_to(base).as_posix()}"
                found.append((rel, path))
    return found


def _looks_binary(raw: bytes) -> bool:
    sample = raw[:8192]
    return b"\x00" in sample


def _binary_has_secret(raw: bytes, sentinels: tuple[str, ...]) -> bool:
    from ageval.evidence.redaction import scan_for_secrets

    text = raw.decode("latin-1")
    return bool(scan_for_secrets(text, extra_sentinels=sentinels))


def _write_blob_bytes(root: Path, digest: str, payload: bytes) -> None:
    dest = root / "blobs" / digest[:2] / digest
    if dest.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_bytes(payload)
    os.replace(tmp, dest)


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    raw = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(raw, encoding="utf-8")
    with tmp.open("a", encoding="utf-8") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _read_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        _invalid(f"checkpoint manifest missing: {path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        _bad_type(f"checkpoint {path.name} is not an object")
    if data.get("format") != CHECKPOINT_FORMAT:
        msg = f"checkpoint format must be {CHECKPOINT_FORMAT}"
        raise ConfigError(ERROR_INVALID_FORMAT, msg, location="/format")
    return data


def _safe_rel(root: Path, rel: str) -> Path:
    if not rel or rel.startswith(("/", "\\")) or ".." in Path(rel).parts:
        _invalid(f"checkpoint path rejected: {rel}")
    parts = Path(rel).parts
    if not parts or parts[0] not in _ROOTS:
        _invalid(f"checkpoint path is outside the box roots: {rel}")
    return root.joinpath(*parts)


def _prune_empty_dirs(box: Path) -> None:
    for prefix in _ROOTS:
        base = box / prefix
        if not base.is_dir():
            continue
        for dirpath, _dirnames, _filenames in os.walk(base, topdown=False):
            current = Path(dirpath)
            if current == base or not current.is_dir():
                continue
            if not any(current.iterdir()):
                current.rmdir()
