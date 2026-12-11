"""CLI ``results get``, ``list``, ``get-suite``, and ``list-suites`` commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_results_commands
from ageval.cli.errors import cli_error_boundary
from ageval.cli.present import emit
from ageval.cli.results import results_app


@results_app.command("get")
def results_get_command(
    run_id: Annotated[
        str,
        typer.Argument(help="Attempt run_id previously uploaded."),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", help="Directory to extract the result bundle into."),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Download and extract an Attempt result bundle."""
    with cli_error_boundary():
        summary = build_results_commands().get_attempt_result(
            run_id, out_dir=out, registry_url=registry_url
        )
    emit(summary)


@results_app.command("list")
def results_list_command(
    dataset_id: Annotated[
        str | None,
        typer.Option("--dataset-id", help="Filter by dataset_id."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """List Attempt results visible to the current credentials."""
    with cli_error_boundary():
        summary = build_results_commands().list_attempt_results(
            dataset_id=dataset_id,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("get-suite")
def results_get_suite_command(
    suite_run_id: Annotated[
        str,
        typer.Argument(help="Suite run id (registry or local)."),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Optional directory to extract the suite archive into."),
    ] = None,
    local: Annotated[
        Path | None,
        typer.Option(
            "--local",
            help="Read from local Dataset .ageval/suite-runs/ (no registry).",
        ),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Get suite/job result meta; optionally extract archive from registry."""
    with cli_error_boundary():
        summary = build_results_commands().get_suite_result(
            suite_run_id,
            out_dir=out,
            local=local,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("list-suites")
def results_list_suites_command(
    dataset_id: Annotated[
        str | None,
        typer.Option("--dataset-id", help="Filter by dataset_id."),
    ] = None,
    local: Annotated[
        Path | None,
        typer.Option(
            "--local",
            help="List local Dataset .ageval/suite-runs/ (no registry).",
        ),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """List suite/job results (registry or --local Dataset path)."""
    with cli_error_boundary():
        summary = build_results_commands().list_suite_results(
            dataset_id=dataset_id,
            local=local,
            registry_url=registry_url,
        )
    emit(summary)
