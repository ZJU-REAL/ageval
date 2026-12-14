#!/usr/bin/env python3
"""Machine-check web UI tokens and SPA chrome invariants.

Checks:
  1. Mapped CSS variables across apps/shared and website only hold CANONICAL values.
  2. No raw hex outside the token/theme files and owl/sketch brand assets.
  3. No raw <select>/<option> controls in Hub/Viewer SPA (use shared shadcn Select).
  4. No Tailwind generic gray utilities (slate/zinc/gray/neutral/stone) in SPA code.

Run: python3 scripts/check_design_tokens.py  (exit 1 on any failure)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Field Notes Warm Archival Palette: token -> (light, dark)
CANONICAL: dict[str, tuple[str, ...]] = {
    "canvas": ("#F8F6ED", "#151918"),
    "canvas-soft": ("#F1EFE3", "#1A201E"),
    "canvas-soft-2": ("#EAE7D9", "#232C29"),
    "sidebar": ("#F3F0E4", "#181E1C"),
    "card": ("#FFFEF9", "#1B211F"),
    "card-warm": ("#FFFDF5", "#1F2724"),
    "hairline": ("#D8D7C9", "#2A3431"),
    "hairline-soft": ("#E4E3D6", "#222B28"),
    "hairline-strong": ("#B4B5A5", "#41504B"),
    "ink": ("#243735", "#E9ECE4"),
    "body": ("#4C5C58", "#A8B6AF"),
    "docs-body": ("#4C5C58", "#9BAAA3"),
    "mute": ("#6B7B76", "#7F8F88"),
    "link": ("#227164", "#54B8A3"),
    "link-deep": ("#A54728", "#E07B55"),
    "accent": ("#A54728", "#E07B55"),
    "accent-soft": ("#F2E4DC", "#31211B"),
    "cta": ("#243735", "#E9ECE4"),
    "cta-deep": ("#18554B", "#FFFEF9"),
    "on-cta": ("#F8F6ED", "#151918"),
    "on-accent": ("#FFFEF9", "#151918"),
    "error": ("#B8422B", "#EE7A5C"),
    "error-soft": ("#F5E2DD", "#331E19"),
    "warning": ("#C98617", "#F2BA56"),
    "warning-soft": ("#F5EBD6", "#332919"),
    "link-soft": ("#E1ECE6", "#1E302B"),
    "star": ("#C98617", "#F2BA56"),
    "tone-setup": ("#246E62", "#54B8A3"),
    "tone-exec": ("#AC502C", "#E2825B"),
    "tone-evidence": ("#455884", "#84A3DF"),
    "tone-note": ("#7C5C3A", "#D0A97C"),
    "nav-home": ("#246E62", "#68C4A0"),
    "nav-datasets": ("#227164", "#54B8A3"),
    "nav-leaderboard": ("#A54728", "#E07B55"),
    "nav-plugins": ("#7C5C3A", "#D0A97C"),
    "nav-agents": ("#455884", "#84A3DF"),
    "nav-models": ("#526A3B", "#9EC47C"),
    "nav-inbox": ("#B05638", "#E68C6E"),
    "nav-orgs": ("#3E5B6E", "#7FB2CC"),
    "code-bg": ("#F1EFE3", "#181E1C"),
}

# (file, css var, canonical token, required)
VAR_MAP: list[tuple[str, str, str, bool]] = [
    # shared SPA tokens (--viewer-* vocabulary; Hub/Viewer @import this file)
    *(
        ("apps/shared/css/tokens.css", f"--viewer-{var}", token, True)
        for var, token in [
            ("canvas", "canvas"),
            ("canvas-soft", "canvas-soft"),
            ("canvas-soft-2", "canvas-soft-2"),
            ("sidebar", "sidebar"),
            ("card", "card"),
            ("card-warm", "card-warm"),
            ("hairline", "hairline"),
            ("hairline-soft", "hairline-soft"),
            ("hairline-strong", "hairline-strong"),
            ("ink", "ink"),
            ("body", "body"),
            ("mute", "mute"),
            ("link", "link"),
            ("link-deep", "link-deep"),
            ("accent", "accent"),
            ("accent-soft", "accent-soft"),
            ("cta", "cta"),
            ("cta-deep", "cta-deep"),
            ("on-cta", "on-cta"),
            ("on-accent", "on-accent"),
            ("error", "error"),
            ("error-soft", "error-soft"),
            ("warning", "warning"),
            ("warning-soft", "warning-soft"),
            ("link-soft", "link-soft"),
            ("star", "star"),
            ("tone-setup", "tone-setup"),
            ("tone-exec", "tone-exec"),
            ("tone-evidence", "tone-evidence"),
            ("tone-note", "tone-note"),
            ("nav-home", "nav-home"),
            ("nav-datasets", "nav-datasets"),
            ("nav-leaderboard", "nav-leaderboard"),
            ("nav-plugins", "nav-plugins"),
            ("nav-agents", "nav-agents"),
            ("nav-models", "nav-models"),
            ("nav-inbox", "nav-inbox"),
            ("nav-orgs", "nav-orgs"),
            ("code-bg", "code-bg"),
            ("row-hover", "card-warm"),
        ]
    ),
    # docs (fumadocs vars + prose link vars)
    ("website/src/app/global.css", "--color-fd-background", "canvas", True),
    ("website/src/app/global.css", "--color-fd-foreground", "ink", True),
    ("website/src/app/global.css", "--color-fd-muted", "canvas-soft", True),
    ("website/src/app/global.css", "--color-fd-muted-foreground", "docs-body", True),
    ("website/src/app/global.css", "--color-fd-card", "card", True),
    ("website/src/app/global.css", "--color-fd-secondary", "canvas-soft-2", True),
    ("website/src/app/global.css", "--color-fd-primary", "link", True),
    ("website/src/app/global.css", "--color-fd-ring", "accent", True),
    ("website/src/app/global.css", "--color-fd-border", "hairline", True),
    ("website/src/app/global.css", "--ageval-link", "link", True),
    ("website/src/app/global.css", "--ageval-link-deep", "link-deep", True),
    # landing accents
    ("website/src/components/landing/landing.css", "--accent", "accent", True),
    ("website/src/components/landing/landing.css", "--accent-alt", "link", True),
]

# Hex literals are allowed only in these files (token definitions + owl/sketch assets).
HEX_ALLOWLIST = {
    "website/src/app/global.css",
    "website/src/components/landing/landing.css",
    "website/src/components/landing/sketch-stage.css",
    "website/src/components/landing/sketches.tsx",
    "apps/shared/css/tokens.css",
    "website/src/components/owl-flat.tsx",
    "apps/shared/components/owl-icon.tsx",
}

HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b")
ASSIGN_RE = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")
RAW_SELECT_RE = re.compile(r"<(?:select|option)\b")
TW_GRAY_RE = re.compile(
    r"\b(?:bg|text|border|ring|from|to|via)-(?:slate|zinc|gray|neutral|stone)-\d+"
)


def norm(hexes: list[str]) -> set[str]:
    return {h.lower() for h in hexes}


def check_vars(errors: list[str]) -> None:
    by_file: dict[str, dict[str, set[str]]] = {}
    for rel, var, _token, _req in VAR_MAP:
        if rel not in by_file:
            assigns: dict[str, set[str]] = {}
            for m in ASSIGN_RE.finditer((REPO / rel).read_text(encoding="utf-8")):
                assigns.setdefault(m.group(1), set()).update(norm(HEX_RE.findall(m.group(2))))
            by_file[rel] = assigns
        values = by_file[rel].get(var)
        if values is None:
            errors.append(f"{rel}: variable {var} not defined")
            continue
        token = next(t for f, v, t, _ in VAR_MAP if f == rel and v == var)
        allowed = norm(list(CANONICAL[token]))
        bad = values - allowed
        if bad:
            errors.append(
                f"{rel}: {var} holds non-canonical {sorted(bad)} "
                f"(token '{token}' allows {sorted(allowed)})"
            )


def check_raw_hex(errors: list[str]) -> None:
    for root in ("website/src", "apps/shared", "apps/hub/src", "apps/viewer/src"):
        for path in (REPO / root).rglob("*"):
            if path.suffix not in {".ts", ".tsx", ".css"} or not path.is_file():
                continue
            rel = path.relative_to(REPO).as_posix()
            if rel in HEX_ALLOWLIST:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                m = HEX_RE.search(line)
                if m:
                    errors.append(f"{rel}:{i}: raw hex outside token files: {m.group(0)}")


def check_spa_chrome(errors: list[str]) -> None:
    for root in ("apps/shared", "apps/hub/src", "apps/viewer/src"):
        for path in (REPO / root).rglob("*"):
            if path.suffix not in {".ts", ".tsx", ".css"} or not path.is_file():
                continue
            rel = path.relative_to(REPO).as_posix()
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if path.suffix == ".tsx":
                    sel = RAW_SELECT_RE.search(line)
                    if sel:
                        errors.append(
                            f"{rel}:{i}: raw {sel.group(0)}> forbidden; use shared Select"
                        )
                gray = TW_GRAY_RE.search(line)
                if gray:
                    errors.append(f"{rel}:{i}: non-semantic Tailwind palette {gray.group(0)!r}")


def main() -> int:
    errors: list[str] = []
    check_vars(errors)
    check_raw_hex(errors)
    check_spa_chrome(errors)
    if errors:
        print("design-token check FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("design-token check OK (shared SPA tokens + website + chrome invariants)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
