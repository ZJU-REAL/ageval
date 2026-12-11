"""CLI campaign command."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_campaign_runner
from ageval.cli.app import app
from ageval.cli.cmd_agent import AGENT_OPTION_HELP, MODEL_OPTION_HELP, resolve_agent_option
from ageval.cli.errors import cli_error_boundary
from ageval.cli.present import emit


@app.command("campaign")
def campaign_command(
    package: Annotated[
        Path,
        typer.Argument(help="Dataset root (ageval.dataset/1) for campaign matrix."),
    ],
    task: Annotated[
        list[str],
        typer.Option("--task", help="Member task id; repeat for a task axis."),
    ],
    matrix: Annotated[
        list[str] | None,
        typer.Option(
            "--matrix",
            help=(
                "Axis as /parameters/...=[json-array] or "
                "/agent_profiles/<role>/model/id|executor|options/<key>=[json-array]."
            ),
        ),
    ] = None,
    profiles: Annotated[
        Path | None,
        typer.Option(
            "--profiles",
            help="Alternate profiles.yaml replacing Dataset-root job bindings.",
        ),
    ] = None,
    agent: Annotated[
        list[str] | None,
        typer.Option("--agent", help=AGENT_OPTION_HELP),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help=MODEL_OPTION_HELP),
    ] = None,
    keep_vendor_raw: Annotated[
        bool,
        typer.Option(
            "--keep-vendor-raw",
            help=(
                "Keep invocation vendor raw / layer B after trajectory seal. "
                "Default: drop. Independent of --keep-workspace."
            ),
        ),
    ] = False,
) -> None:
    """Foreground serial campaign over a parameter matrix."""
    resolved_profiles = resolve_agent_option(agent, profiles, model=model)
    run_campaign = build_campaign_runner()
    with cli_error_boundary(handle_runtime_config=True):
        summary = asyncio.run(
            run_campaign(
                package,
                list(task),
                matrix_args=list(matrix or []),
                profiles_path=resolved_profiles,
                keep_vendor_raw=keep_vendor_raw,
            )
        )
    emit(summary)
    code = 0 if summary.get("all_pass") else 1
    raise typer.Exit(code=code)
