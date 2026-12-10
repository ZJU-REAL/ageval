"""Validate any present skill packages under skills/ + .agents/skills symlink."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills"
AGENTS_SKILLS = REPO / ".agents" / "skills"


def _frontmatter(text: str) -> str:
    assert text.startswith("---\n"), "missing frontmatter start"
    end = text.index("\n---\n", 4)
    return text[4:end]


def _present_skills() -> list[Path]:
    if not SKILLS.is_dir():
        return []
    return sorted(p.parent for p in SKILLS.glob("*/SKILL.md"))


def test_agents_skills_symlink_resolves_when_skills_present() -> None:
    present = _present_skills()
    if not present:
        return
    assert AGENTS_SKILLS.resolve() == SKILLS.resolve()
    for skill_dir in present:
        assert (AGENTS_SKILLS / skill_dir.name / "SKILL.md").is_file(), skill_dir.name


def test_present_skills_have_valid_frontmatter_and_no_readme_clutter() -> None:
    for skill_dir in _present_skills():
        name = skill_dir.name
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        fm = _frontmatter(text)
        m = re.search(r"^name:\s*(\S+)\s*$", fm, re.M)
        assert m, f"name missing in {name}"
        assert m.group(1) == name
        assert re.search(r"^description:\s*", fm, re.M), name
        assert not (skill_dir / "README.md").exists(), f"unexpected README.md in {name}"
