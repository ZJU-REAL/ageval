#!/usr/bin/env python3
"""Check public documentation hygiene: banned terms, issue numbers, links, machine paths."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PUBLIC_GLOBS = (
    "README.md",
    "README.zh-CN.md",
    "website/content/**/*.mdx",
    "website/src/components/landing/copy.ts",
    "examples/**/README.md",
    "examples/**/README.zh-CN.md",
)

OUTWARD_ISSUE_GLOBS = (
    *PUBLIC_GLOBS,
    "plugins/*/README.md",
    "src/ageval/plugins/contrib/*/README.md",
)

# Whole-phrase bans on public surfaces. CLI flags and forbidden-field teaching are skipped per line.
BANNED = (
    "题包",
    "证据包",
    "金标",
    "一等评测维度",
    "first-class eval",
    "first-class evaluation",
    "harness 之下",
    "harness beneath",
    "硬顶",
    "hard ceiling",
    "hard ceilings",
    "赢家",
    "exclusive-slot winner",
    "exclusive winner",
    "相位",
    "盒子",
    "箱子",
    "打分盒",
    "scoring box",
    "agent box",
    "Attempt box",
    "可见 Attempt",
    "job 文档",
    "job document",
    r"(?<!-)task package(?!s)",
    "NARROW SURFACE",
    "设计口令",
    "契约薄",
    "实现可胖",
    "实现自由",
    "fail-closed",
    "fail closed",
    "fail-open",
    "host-loop",
    "in-box",
    "in-image",
    "机制卡",
    "字段糖",
    "硬切",
    "一层 C",
    "层 C",
    "层 B",
    r"\blayer[- ]?[BC]\b",
    "观察袋",
    "插件袋",
    "探测管子",
    "密封轨迹",
    "oneshot",
    "证据等级",
    "evidence grade",
    "evidence-grade",
    "勾选机",
)

ALLOW_IF_LINE_HAS = (
    "provider.kind",
    "--kind",
    "deepseek-harness",
    "kind: port",
    "kind:port",
    "acp-oneshot",
    "slots.py",
    "replace-slot",
    "slots:",
)

_URL_RE = re.compile(r"https?://\S+")
_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b")
_ISSUE_RE = re.compile(r"(?:Issue\s+#\d+|\B#\d+\b)")
_ABS_DOCS_LINK_RE = re.compile(r"\]\(/docs/")
_MACHINE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/[A-Za-z0-9_.-]+/")


def _iter_globs(globs: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for g in globs:
        out.extend(ROOT.glob(g))
    return sorted({p for p in out if p.is_file()})


def iter_public_files() -> list[Path]:
    return _iter_globs(PUBLIC_GLOBS)


def line_allowed(line: str) -> bool:
    return any(tok in line for tok in ALLOW_IF_LINE_HAS)


def _tracked_markdown() -> list[Path]:
    out = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    return [ROOT / f for f in out if f.endswith((".md", ".mdx")) and (ROOT / f).is_file()]


def main() -> int:
    hits: list[str] = []
    public_files = iter_public_files()
    for path in public_files:
        rel = path.relative_to(ROOT)
        for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line_allowed(raw):
                continue
            for phrase in BANNED:
                pat = (
                    phrase
                    if phrase.startswith("(?")
                    or phrase.startswith(r"(")
                    or phrase.startswith(r"\b")
                    else re.escape(phrase)
                )
                if re.search(pat, raw, flags=re.IGNORECASE if phrase.isascii() else 0):
                    hits.append(f"{rel}:{i}: banned term {phrase!r}")

    for path in _iter_globs(OUTWARD_ISSUE_GLOBS):
        rel = path.relative_to(ROOT)
        for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            cleaned = _HEX_RE.sub("", _URL_RE.sub("", raw))
            m = _ISSUE_RE.search(cleaned)
            if m:
                hits.append(f"{rel}:{i}: issue number {m.group(0)!r} in outward doc")

    for path in sorted((ROOT / "website/content/docs").rglob("*.mdx")):
        rel = path.relative_to(ROOT)
        for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _ABS_DOCS_LINK_RE.search(raw):
                hits.append(
                    f"{rel}:{i}: absolute /docs/ link drops locale prefix; use relative ./ or ../"
                )

    for path in _tracked_markdown():
        rel = path.relative_to(ROOT)
        for i, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            m = _MACHINE_PATH_RE.search(raw)
            if m:
                hits.append(f"{rel}:{i}: machine-specific absolute path {m.group(0)!r}")

    if hits:
        print("public doc checks FAILED:")
        print("\n".join(hits))
        return 1
    print(f"ok ({len(public_files)} public files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
