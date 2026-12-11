"""Host env bootstrap: load ``.env`` files into process env as credential locators only.

Values are injected into the process environment for executor projection. Never
written into lock digests, package YAML, or evidence. Existing process env wins.
"""

from __future__ import annotations

import os
from pathlib import Path

from ageval.config.dotenv import apply_dotenv_file_into, load_host_env_into


def apply_dotenv_file(path: Path, *, override: bool = False) -> int:
    """Apply one dotenv file. Returns number of keys newly set (or overridden)."""
    return apply_dotenv_file_into(path, os.environ, override=override)


def load_host_env_files(*, package_root: Path) -> list[str]:
    """Load package / cwd / repo ``.env`` without overriding existing process env."""
    return load_host_env_into(os.environ, package_root=package_root)
