"""Web surface test boundary: no JS component/snapshot test files under apps/ or website/."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_FORBIDDEN = re.compile(r"(?:\.test\.|\.spec\.|__tests__|__snapshots__)")


def test_no_web_component_or_snapshot_test_files() -> None:
    offenders: list[str] = []
    for root in ("apps", "website"):
        base = REPO / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if "node_modules" in path.parts or ".next" in path.parts or "dist" in path.parts:
                continue
            rel = path.relative_to(REPO).as_posix()
            if _FORBIDDEN.search(rel):
                offenders.append(rel)
    assert offenders == []
