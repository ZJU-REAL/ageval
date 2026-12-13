"""CLI for re-executing retained terminal or MCP actions in a fresh environment."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_replay_attempt
from ageval.cli.app import app
from ageval.cli.present import emit
from ageval.cli.recovery_state import resolve_keep_recovery_state


@app.command("replay")
def replay_command(
    dataset: Annotated[
        Path,
        typer.Argument(help="Dataset root that holds the source Attempt."),
    ],
    run: Annotated[
        str,
        typer.Option("--run", help="Source attempt id whose retained actions to execute."),
    ],
    evaluate: Annotated[
        bool,
        typer.Option(
            "--evaluate",
            help="Grade new artifacts with evaluator.py. Omit leaves the replay unevaluated.",
        ),
    ] = False,
    profiles: Annotated[
        Path | None,
        typer.Option(
            "--profiles",
            help="Explicit ageval.profiles/1 override for environment or profile changes.",
        ),
    ] = None,
    mcp_overrides: Annotated[
        str | None,
        typer.Option(
            "--mcp-overrides",
            help="Explicit MCP server overrides (YAML/JSON file path or inline JSON mapping).",
        ),
    ] = None,
    comparator: Annotated[
        str | None,
        typer.Option(
            "--comparator",
            help="Comparator id for MCP replay (mcp_semantic_json or exact_json).",
        ),
    ] = None,
    ignore_field: Annotated[
        list[str] | None,
        typer.Option(
            "--ignore-field",
            help="Volatile JSON field or path to ignore during semantic comparison (repeatable).",
        ),
    ] = None,
    keep_recovery_state: Annotated[
        bool | None,
        typer.Option(
            "--keep-recovery-state/--no-keep-recovery-state",
            help="Retention for the new Attempt. Same flag as ageval run.",
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Write the replay report as JSON."),
    ] = False,
) -> None:
    """Execute a retained terminal or MCP action sequence in a new environment."""
    retain = resolve_keep_recovery_state(keep_recovery_state)
    code, report = asyncio.run(
        build_replay_attempt()(
            dataset,
            run,
            evaluate=evaluate,
            keep_recovery_state=retain,
            profiles_path=profiles,
            mcp_overrides=mcp_overrides,
            comparator=comparator,
            ignore_fields=ignore_field,
        )
    )
    emit(report, json_out=json_out)
    if code != 0:
        raise typer.Exit(code=code)
