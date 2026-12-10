"""Provider L0 architecture boundaries."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

_DOCKER_EXEC = re.compile(r"""docker\s+exec|['"]docker['"],\s*['"]exec['"]""")
_ENV_KIND_BRANCH = re.compile(r"""\bkind\s*==\s*['"](?:docker|e2b|daytona|ssh|local)['"]""")
_DOCKER_EXEC_ALLOWLIST = frozenset(
    {
        "src/ageval/plugins/contrib/ssh/host.py",
    }
)


def test_src_does_not_import_tests() -> None:
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                continue
            if "from tests" in s or "import tests" in s:
                offenders.append(f"{path}:{s}")
    assert offenders == []


def test_composition_does_not_wire_provider_probe() -> None:
    text = (SRC / "ageval" / "application" / "composition.py").read_text(encoding="utf-8")
    assert "LocalProcessProvider" not in text
    assert "run_provider_probe" not in text
    assert "provider_probe" not in text


def test_provider_helper_not_imported_from_src() -> None:
    for path in (SRC / "ageval").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "provider_probe_child" not in text


def test_docker_exec_stays_in_docker_and_ssh_plugins() -> None:
    offenders: list[str] = []
    for path in (SRC / "ageval").rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("src/ageval/plugins/contrib/docker/") or rel in _DOCKER_EXEC_ALLOWLIST:
            continue
        if _DOCKER_EXEC.search(path.read_text(encoding="utf-8")):
            offenders.append(rel)
    assert offenders == []


def test_no_environment_kind_branching_outside_contrib_plugins() -> None:
    offenders: list[str] = []
    for path in (SRC / "ageval").rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("src/ageval/plugins/contrib/"):
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _ENV_KIND_BRANCH.search(line):
                offenders.append(f"{rel}:{i}:{line.strip()}")
    assert offenders == []
