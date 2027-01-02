"""User-facing skills layout (`skills/` for `npx skills add ZJU-REAL/ageval`)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills"
AGENTS_SKILLS = REPO / ".agents" / "skills"

EXPECTED = (
    "ageval-cli",
    "ageval-config-package",
    "ageval-plugin",
    "ageval-sdk-harness",
    "eval-ops-pitfalls",
)


def _frontmatter(text: str) -> str:
    assert text.startswith("---\n"), "missing frontmatter start"
    end = text.index("\n---\n", 4)
    return text[4:end]


def test_no_agents_skills_symlink_pollution() -> None:
    """User-facing skills live in skills/ only; do not inject them into repo-dev agents."""
    assert not AGENTS_SKILLS.exists() and not AGENTS_SKILLS.is_symlink()


def test_user_skills_have_valid_frontmatter_and_no_readme_clutter() -> None:
    for name in EXPECTED:
        skill_dir = SKILLS / name
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.is_file(), skill_dir
        text = skill_md.read_text(encoding="utf-8")
        fm = _frontmatter(text)
        m = re.search(r"^name:\s*(\S+)\s*$", fm, re.M)
        assert m, f"name missing in {name}"
        assert m.group(1) == name
        assert re.search(r"^description:\s*", fm, re.M), name
        assert not (skill_dir / "README.md").exists(), f"unexpected README.md in {name}"


def _registered_cli_commands() -> set[str]:
    from ageval.cli.main import app

    names: set[str] = set()
    for cmd in app.registered_commands:
        if cmd.name:
            names.add(cmd.name)
        elif cmd.callback is not None:
            names.add(cmd.callback.__name__.replace("_", "-"))
    for group in app.registered_groups:
        if group.name:
            names.add(group.name)
    return names


def _extract_cli_commands_from_skill(text: str) -> set[str]:
    # Strip YAML frontmatter so prose tokens like "lock/run" are not scanned.
    body = text.split("\n---\n", 1)[1] if text.startswith("---\n") else text
    found: set[str] = set()
    # Inline backtick invocations: `ageval <cmd> ...` or `uv run ageval <cmd> ...`
    for match in re.finditer(r"`(?:uv run\s+)?ageval\s+([a-z][a-z0-9-]*)\b", body):
        found.add(match.group(1))
    # Fenced shell code blocks: lines starting with `ageval <cmd>` or `uv run ageval <cmd>`
    in_fence = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            continue
        match = re.match(r"^\s*(?:uv run\s+)?ageval\s+([a-z][a-z0-9-]*)\b", line)
        if match:
            found.add(match.group(1))
    return found


def test_cli_skill_commands_exist_in_production_cli() -> None:
    skill = (SKILLS / "ageval-cli" / "SKILL.md").read_text(encoding="utf-8")
    registered = _registered_cli_commands()
    claimed = _extract_cli_commands_from_skill(skill)
    assert claimed, "cli skill must document ageval commands"
    unknown = sorted(claimed - registered)
    assert unknown == [], f"skills/ageval-cli/SKILL.md cites unknown CLI commands: {unknown}"
    missing = sorted(registered - claimed)
    assert missing == [], f"skills/ageval-cli/SKILL.md omits shipped CLI commands: {missing}"


def test_user_skills_example_paths_exist_on_disk() -> None:
    pattern = re.compile(r"(?<![A-Za-z0-9_./-])(examples/[A-Za-z0-9_./-]+)")
    missing: list[str] = []
    for name in EXPECTED:
        for path in sorted((SKILLS / name).rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".yaml", ".yml"}:
                continue
            text = path.read_text(encoding="utf-8")
            for match in pattern.finditer(text):
                rel = match.group(1).rstrip(".,:;)")
                if not (REPO / rel).exists():
                    missing.append(f"{path.relative_to(REPO).as_posix()}: {rel}")
    assert missing == [], f"skills/ references non-existent example paths: {missing}"


def test_user_skills_have_no_dead_docs_design_refs() -> None:
    offenders: list[str] = []
    for name in EXPECTED:
        for path in sorted((SKILLS / name).rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".yaml", ".yml"}:
                continue
            text = path.read_text(encoding="utf-8")
            if "docs/design" in text or "docs/PRD" in text or "docs/glossary" in text:
                offenders.append(path.relative_to(REPO).as_posix())
    assert offenders == []
