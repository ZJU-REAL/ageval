"""Structural layout invariants for services/registry."""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "services" / "registry"

_PERSISTED_AGGREGATES = ("packages", "results", "shares", "inbox", "orgs", "hosted")
_ALLOWED_ROOT_MODULES = frozenset(
    {
        "__init__.py",
        "access.py",
        "app.py",
        "asgi.py",
        "backend.py",
        "clock.py",
        "dataset.py",
        "envload.py",
        "errors.py",
        "paging.py",
        "spool.py",
        "upload_slots.py",
    }
)


def test_registry_init_files_do_not_reexport() -> None:
    offenders: list[str] = []
    for path in sorted(REGISTRY.rglob("__init__.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                continue
            offenders.append(f"{path.relative_to(REGISTRY)}:{node.lineno}:{type(node).__name__}")
    assert offenders == []


def test_registry_http_does_not_import_stores_or_schema() -> None:
    offenders: list[str] = []
    for path in sorted((REGISTRY / "http").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and any(
                    banned in node.module for banned in (".store", "db.schema", "content.blobs")
                )
            ):
                offenders.append(f"{path.name}:{node.lineno}: from {node.module}")
    assert offenders == []


def test_registry_stores_do_not_import_other_stores_services_or_http() -> None:
    offenders: list[str] = []
    for path in sorted(REGISTRY.rglob("store.py")):
        agg = path.parent.name
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("services.registry.")
            ):
                parts = node.module.split(".")
                if (len(parts) >= 3 and parts[2] == "http") or (
                    len(parts) >= 4 and parts[2] != agg and parts[3] in {"store", "service"}
                ):
                    offenders.append(f"{path.relative_to(REGISTRY)}:{node.lineno}: {node.module}")
    assert offenders == []


def test_registry_root_modules_stay_bounded() -> None:
    found = {path.name for path in REGISTRY.glob("*.py")}
    extra = sorted(found - _ALLOWED_ROOT_MODULES)
    assert extra == [], f"new root module(s) in services/registry/: {extra}"


def test_registry_persisted_aggregates_have_expected_shape() -> None:
    for agg in _PERSISTED_AGGREGATES:
        agg_dir = REGISTRY / agg
        for required in ("service.py", "store.py", "protocol.py", "queries.py", "rows.py"):
            assert (agg_dir / required).is_file(), f"missing {agg}/{required}"


def test_registry_sql_adapter_has_no_ddl() -> None:
    tree = ast.parse((REGISTRY / "db" / "sql_adapter.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "CREATE TABLE IF NOT EXISTS" not in node.value
