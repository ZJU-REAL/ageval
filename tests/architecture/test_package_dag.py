"""Top-level ``src/ageval/`` subpackages must form a strict acyclic DAG.

Scans every Python file under ``src/ageval/`` via AST (both module-level and
function-local imports, absolute and relative) and fails on any cycle of any
length or any reverse layer leak.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO / "src" / "ageval"

_OUTER_LAYERS = frozenset({"application", "viewer", "cli"})
_LEAF_PACKAGES = frozenset({"control", "environments", "model"})
_CORE_PACKAGES = frozenset(
    {
        "control",
        "environments",
        "model",
        "config",
        "evidence",
        "harbor",
        "runtime",
        "evaluation",
        "plugins",
        "agents",
        "registry",
        "attempt",
    }
)


def _subpackages() -> set[str]:
    return {
        child.name
        for child in PKG_ROOT.iterdir()
        if child.is_dir() and not child.name.startswith("_") and not child.name.startswith(".")
    }


def _collect_edges() -> tuple[dict[tuple[str, str], list[str]], int]:
    """Return ``{(src_pkg, dst_pkg): ['rel:line: target', ...]}`` and file count."""
    known = _subpackages()
    edges: dict[tuple[str, str], list[str]] = defaultdict(list)
    file_count = 0

    for py in sorted(PKG_ROOT.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        file_count += 1
        rel = py.relative_to(PKG_ROOT)
        parts = rel.parts
        if len(parts) < 2:
            continue
        src_pkg = parts[0]
        if src_pkg not in known:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("ageval."):
                        dst = alias.name.split(".")[1]
                        if dst in known and dst != src_pkg:
                            edges[(src_pkg, dst)].append(
                                f"{rel.as_posix()}:{node.lineno}: {alias.name}"
                            )
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    base_parts = list(parts[:-1])
                    if node.level - 1 > len(base_parts):
                        continue
                    target_base = base_parts[: len(base_parts) - (node.level - 1)]
                    if node.module:
                        target_base.extend(node.module.split("."))
                        dst = target_base[0] if target_base else ""
                        if dst in known and dst != src_pkg:
                            edges[(src_pkg, dst)].append(
                                f"{rel.as_posix()}:{node.lineno}: {'.' * node.level}{node.module}"
                            )
                    elif not target_base:
                        dots = "." * node.level
                        for alias in node.names:
                            if alias.name in known and alias.name != src_pkg:
                                loc = f"{rel.as_posix()}:{node.lineno}"
                                edges[(src_pkg, alias.name)].append(
                                    f"{loc}: {dots} import {alias.name}"
                                )
                    else:
                        dst = target_base[0]
                        if dst in known and dst != src_pkg:
                            edges[(src_pkg, dst)].append(
                                f"{rel.as_posix()}:{node.lineno}: {'.' * node.level}"
                            )
                elif node.module == "ageval":
                    for alias in node.names:
                        if alias.name in known and alias.name != src_pkg:
                            edges[(src_pkg, alias.name)].append(
                                f"{rel.as_posix()}:{node.lineno}: ageval.{alias.name}"
                            )
                elif node.module and node.module.startswith("ageval."):
                    dst = node.module.split(".")[1]
                    if dst in known and dst != src_pkg:
                        edges[(src_pkg, dst)].append(
                            f"{rel.as_posix()}:{node.lineno}: {node.module}"
                        )
    return edges, file_count


def _strongly_connected_components(nodes: set[str], adj: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index_counter
        index[v] = index_counter
        lowlink[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(adj.get(v, ())):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(sorted(comp))

    for node in sorted(nodes):
        if node not in index:
            strongconnect(node)
    return sccs


def test_top_level_packages_form_strict_acyclic_dag() -> None:
    edges, file_count = _collect_edges()
    assert file_count >= 100, f"expected >= 100 python files under {PKG_ROOT}, scanned {file_count}"
    nodes = _subpackages()
    assert len(nodes) >= 10, f"unexpectedly few subpackages: {sorted(nodes)}"

    adj: dict[str, set[str]] = defaultdict(set)
    for src, dst in edges:
        adj[src].add(dst)

    cycles = [comp for comp in _strongly_connected_components(nodes, adj) if len(comp) > 1]
    if cycles:
        details: list[str] = []
        for comp in cycles:
            comp_set = set(comp)
            details.append(f"Cycle among {comp}:")
            for (s, d), refs in sorted(edges.items()):
                if s in comp_set and d in comp_set:
                    details.append(f"  {s} -> {d} ({len(refs)}): {refs[0]}")
        raise AssertionError("\n".join(details))


def test_no_reverse_layer_leaks() -> None:
    edges, _ = _collect_edges()
    violations: list[str] = []

    for (src, dst), refs in sorted(edges.items()):
        if src in _CORE_PACKAGES and dst in _OUTER_LAYERS:
            violations.append(f"core->outer leak {src} -> {dst}: {refs[0]}")
        if src == "application" and dst in {"viewer", "cli"}:
            violations.append(f"application->ui leak {src} -> {dst}: {refs[0]}")
        if src == "viewer" and dst == "cli":
            violations.append(f"viewer->cli leak {src} -> {dst}: {refs[0]}")
        if src in _LEAF_PACKAGES:
            violations.append(f"leaf package {src} must not import {dst}: {refs[0]}")
        if src == "config" and dst not in {"environments", "model"}:
            violations.append(f"config must not import {dst}: {refs[0]}")
        if src == "harbor" and dst != "config":
            violations.append(f"harbor must only import config, found {dst}: {refs[0]}")
        if src == "runtime" and dst in {"plugins", "attempt", "evaluation"}:
            violations.append(f"runtime must not import {dst}: {refs[0]}")

    assert violations == [], "\n".join(violations)


def test_obsolete_config_modules_stay_deleted() -> None:
    assert not (PKG_ROOT / "config" / "harbor_layout.py").exists()
    assert not (PKG_ROOT / "config" / "load_and_lock.py").exists()
