"""Domain-split subcommands mounted under ``ageval results``."""

from __future__ import annotations

import typer

results_app = typer.Typer(
    name="results",
    help="Upload / fetch Attempt and suite/job result bundles, and analyze sealed runs.",
    no_args_is_help=True,
    add_completion=False,
)
