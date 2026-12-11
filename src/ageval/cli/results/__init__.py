"""Domain-split subcommands mounted under ``ageval results``."""

from __future__ import annotations

import typer

results_app = typer.Typer(
    name="results",
    help="Upload / fetch Attempt and suite/job result bundles, and analyze sealed runs.",
    no_args_is_help=True,
    add_completion=False,
)


def register(app: typer.Typer) -> None:
    """Mount the ``results`` sub-app onto the root Typer app."""
    from ageval.cli.results import (
        admin,  # noqa: F401
        analyze,  # noqa: F401
        query,  # noqa: F401
        shares,  # noqa: F401
        upload,  # noqa: F401
    )

    app.add_typer(results_app, name="results")
