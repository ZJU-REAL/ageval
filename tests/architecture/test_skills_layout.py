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


def test_cli_skill_commands_exist_in_production_cli() -> None:
    skill = (SKILLS / "ageval-cli" / "SKILL.md").read_text(encoding="utf-8")
    cli_dir = REPO / "src" / "ageval" / "cli"
    sources = "\n".join(p.read_text(encoding="utf-8") for p in cli_dir.glob("*.py"))
    claimed = set(
        re.findall(r"`ageval (lock|run|campaign|evidence|status|submit|cancel|preempt)\b", skill)
    )
    assert claimed, "cli skill must document ageval commands"
    for cmd in claimed:
        assert f'@app.command("{cmd}")' in sources, cmd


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
