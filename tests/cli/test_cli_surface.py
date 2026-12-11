"""CLI command registration and argument validation surface tests."""

from __future__ import annotations

from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from ageval.cli.main import app


def _click_group() -> Any:
    return typer.main.get_command(app)


def test_root_commands_registered() -> None:
    commands = set(_click_group().commands)
    expected = {
        "campaign",
        "run",
        "checkpoints",
        "replay",
        "evidence",
        "status",
        "cancel",
        "preempt",
        "executors",
        "publish",
        "release",
        "login",
        "plugin",
        "agent",
        "registry",
        "cache",
        "results",
        "jobs",
        "view",
        "tasks",
        "prepare",
        "lock",
    }
    assert expected <= commands


def test_results_subcommands_registered() -> None:
    results_cmd = _click_group().commands["results"]
    subcommands = set(results_cmd.commands)
    expected = {
        "upload",
        "get",
        "list",
        "upload-suite",
        "get-suite",
        "export-profiles",
        "list-suites",
        "share",
        "unshare",
        "share-snapshot",
        "revoke-snapshot",
        "sync-snapshot",
        "delete",
        "set-visibility",
        "attach-agent",
        "request",
        "inbox",
        "decide",
        "analyze",
        "regrade",
    }
    assert subcommands == expected


def test_registry_subcommands_registered() -> None:
    registry_cmd = _click_group().commands["registry"]
    subcommands = set(registry_cmd.commands)
    expected = {
        "org-create",
        "org-list",
        "org-add-member",
        "org-remove-member",
        "org-set-role",
        "org-transfer",
        "list",
        "show",
        "delete",
        "set-visibility",
        "set-description",
    }
    assert subcommands == expected


@pytest.mark.parametrize(
    ("argv", "expected_error"),
    [
        (
            ["results", "upload-suite", "ds", "--suite-run", "s1", "--task", "t1", "--replace"],
            "slot append must not use --replace",
        ),
        (
            [
                "results",
                "upload-suite",
                "ds",
                "--suite-run",
                "s1",
                "--task",
                "t1",
                "--attempt-index",
                "-1",
            ],
            "attempt-index must be an integer",
        ),
        (
            ["results", "upload-suite", "ds", "--suite-run", "s1", "--run", "r1"],
            "--run requires --task",
        ),
        (["results", "share", "r1", "--kind", "bad", "--share-org", "o1"], "attempt or suite"),
        (["results", "share", "r1"], "--share-org and/or --share-user"),
        (["results", "unshare", "r1", "--kind", "bad", "--share-org", "o1"], "attempt or suite"),
        (["results", "share-snapshot", "ds"], "pass --suite-run or --run"),
        (["results", "sync-snapshot", "ds", "--suite-run", "   "], "pass --suite-run"),
        (["results", "delete", "r1", "--kind", "bad", "--yes"], "attempt or suite"),
        (["results", "delete", "r1"], "refusing to delete without --yes"),
        (
            ["results", "set-visibility", "r1", "--visibility", "hidden"],
            "visibility must be public or private",
        ),
        (["registry", "delete", "org/ds@1.0.0"], "refusing to delete without --yes"),
        (
            ["registry", "set-visibility", "org/ds@1.0.0", "--visibility", "hidden"],
            "visibility must be public or private",
        ),
        (["lock", "ds"], "--task is required"),
        (["publish"], "pass a local Dataset root or --repo"),
    ],
)
def test_cli_validation_guards_exit_2(argv: list[str], expected_error: str) -> None:
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 2, (argv, result.stdout, result.stderr)
    combined = (result.stderr or "") + (result.stdout or "")
    assert expected_error in combined, (argv, combined)
