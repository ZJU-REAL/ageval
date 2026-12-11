"""Thin registrar mounting domain-split ``results`` subcommands."""

from __future__ import annotations

import typer

from ageval.cli.results import (
    admin,  # noqa: F401
    analyze,  # noqa: F401
    query,  # noqa: F401
    results_app,
    shares,  # noqa: F401
    upload,  # noqa: F401
)


def register(app: typer.Typer) -> None:
    """Mount the ``results`` sub-app onto the root Typer app."""
    app.add_typer(results_app, name="results")
