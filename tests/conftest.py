"""Suite-wide isolation. The operator home must not leak into a test."""

from __future__ import annotations

import os
import socketserver
from collections.abc import Iterator

import pytest

from ageval.plugins.contrib.acp.registry import clear_registry_cache

_REQUIRE_PLUGIN_DEPS = frozenset({"1", "true", "yes", "on"})
_ORIG_SERVE_FOREVER = socketserver.BaseServer.serve_forever


def _fast_serve_forever(self: socketserver.BaseServer, poll_interval: float = 0.01) -> None:
    _ORIG_SERVE_FOREVER(self, poll_interval=poll_interval)


socketserver.BaseServer.serve_forever = _fast_serve_forever  # type: ignore[method-assign]


def _plugin_deps_required() -> bool:
    raw = os.environ.get("AGEVAL_REQUIRE_PLUGIN_DEPS", "").strip().lower()
    return raw in _REQUIRE_PLUGIN_DEPS


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """Turn a missing plugin extra into a failure when the plugins job asks for it.

    ``python-core`` installs no miniswe/nooa/dsh extra, so ``importorskip`` stays
    a skip there. ``python-plugins`` sets ``AGEVAL_REQUIRE_PLUGIN_DEPS=1``.
    """
    outcome = yield
    if not _plugin_deps_required():
        return
    report = outcome.get_result()
    if report.when not in {"setup", "call"} or not report.skipped:
        return
    detail = str(report.longrepr)
    if "could not import" not in detail.lower():
        return
    report.outcome = "failed"
    report.longrepr = "plugin dependency required (AGEVAL_REQUIRE_PLUGIN_DEPS=1): " + detail


@pytest.fixture(autouse=True)
def _isolate_ageval_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    monkeypatch.setenv("AGEVAL_HOME", str(tmp_path_factory.mktemp("ageval-home")))
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    clear_registry_cache()
    yield
    clear_registry_cache()
