"""Pure ``.env`` file loader parameterized by target mapping.

Values are injected into the caller-supplied environment mapping for credential
locators only. Never written into lock digests, package YAML, or evidence.
Existing keys win unless ``override=True``.
"""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from pathlib import Path

_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")


def _strip_value(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text[0] in "\"'" and len(text) >= 2 and text[-1] == text[0]:
        return text[1:-1]
    # Inline comment without quotes: KEY=value # comment
    if " #" in text:
        text = text.split(" #", 1)[0].rstrip()
    return text


def apply_dotenv_file_into(
    path: Path,
    target: MutableMapping[str, str],
    *,
    override: bool = False,
) -> int:
    """Apply one dotenv file into *target*. Returns number of keys written."""
    if not path.is_file():
        return 0
    count = 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _LINE_RE.match(line)
        if not m:
            continue
        key, raw_val = m.group(1), m.group(2)
        if not override and key in target:
            continue
        target[key] = _strip_value(raw_val)
        count += 1
    return count


def load_host_env_into(
    target: MutableMapping[str, str],
    *,
    package_root: Path,
) -> list[str]:
    """Load package / cwd / repo ``.env`` into *target* without overriding existing keys.

    Search order (first wins per key because later files skip set keys):
    1. existing entries in *target*
    2. ``package_root/.env``
    3. ``cwd/.env``
    4. walk parents until repo-like root (``pyproject.toml`` + ``src/ageval``) ``.env``
    """
    loaded: list[str] = []
    candidates: list[Path] = [
        package_root / ".env",
        Path.cwd() / ".env",
    ]
    root = package_root.resolve()
    for parent in [root, *root.parents]:
        if (parent / "pyproject.toml").is_file() and (parent / "src" / "ageval").is_dir():
            candidates.append(parent / ".env")
            break
        candidates.append(parent / ".env")

    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        apply_dotenv_file_into(resolved, target, override=False)
        if resolved.is_file():
            loaded.append(str(resolved))
    return loaded
