"""CLI cache list/path/purge commands."""

from __future__ import annotations

from typing import Annotated

import typer

from ageval.application.composition import build_registry_list_commands
from ageval.cli.errors import cli_error_boundary
from ageval.cli.present import emit

cache_app = typer.Typer(
    name="cache",
    help="Inspect / purge local verified package cache.",
    no_args_is_help=True,
    add_completion=False,
)


@cache_app.command("list")
def cache_list_command() -> None:
    """List verified entries under AGEVAL_CACHE_ROOT / .ageval/cache."""
    emit(build_registry_list_commands().cache_list())


@cache_app.command("path")
def cache_path_command(
    ref: Annotated[
        str,
        typer.Argument(help="Package ref already present in the local cache."),
    ],
) -> None:
    """Print filesystem path of a verified cache entry."""
    with cli_error_boundary():
        summary = build_registry_list_commands().cache_path(ref)
    emit(summary)


@cache_app.command("purge")
def cache_purge_command(
    target: Annotated[
        str | None,
        typer.Argument(help="Ref to purge, or 'all'. Default: all."),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirm destructive purge."),
    ] = False,
) -> None:
    """Delete verified cache entries (requires --yes)."""
    with cli_error_boundary():
        summary = build_registry_list_commands().cache_purge(target, yes=yes)
    emit(summary)


def register(app: typer.Typer) -> None:
    """Mount the ``cache`` sub-app onto the root Typer app."""
    app.add_typer(cache_app, name="cache")
