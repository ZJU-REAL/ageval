"""Web surface test boundary: no JS component/snapshot test files under apps/ or website/."""

from __future__ import annotations

import os
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_FORBIDDEN = re.compile(r"(?:\.test\.|\.spec\.|__tests__|__snapshots__)")
_PRUNE_DIRS = frozenset({"node_modules", ".next", "dist", ".venv", ".turbo"})


def test_no_web_component_or_snapshot_test_files() -> None:
    offenders: list[str] = []
    for root in ("apps", "website"):
        base = REPO / root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _PRUNE_DIRS]
            for name in filenames:
                rel = (Path(dirpath) / name).relative_to(REPO).as_posix()
                if _FORBIDDEN.search(rel):
                    offenders.append(rel)
    assert offenders == []
