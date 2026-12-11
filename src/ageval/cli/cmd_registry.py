"""CLI registry package commands and ``registry`` sub-app registrar."""

from __future__ import annotations

from typing import Annotated

import typer

from ageval.application.composition import build_registry_list_commands
from ageval.cli.errors import cli_error_boundary, exit_error
from ageval.cli.present import emit

registry_app = typer.Typer(
    name="registry",
    help="List/show packages and orgs on the configured Registry.",
    no_args_is_help=True,
    add_completion=False,
)


@registry_app.command("list")
def registry_list_command(
    prefix: Annotated[
        str | None,
        typer.Option("--prefix", help="Filter by dataset_id prefix."),
    ] = None,
    visibility: Annotated[
        str | None,
        typer.Option("--visibility", help="public | private (requires scope for private)."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """List package releases visible to the current credentials."""
    with cli_error_boundary():
        summary = build_registry_list_commands().list_packages(
            dataset_id_prefix=prefix,
            visibility=visibility,
            registry_url=registry_url,
        )
    emit(summary)


@registry_app.command("show")
def registry_show_command(
    ref: Annotated[
        str,
        typer.Argument(help="Package ref: dataset_id@version or @sha256:…"),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Show release metadata (digest, size, visibility)."""
    with cli_error_boundary():
        summary = build_registry_list_commands().show_package(ref, registry_url=registry_url)
    emit(summary)


@registry_app.command("delete")
def registry_delete_command(
    ref: Annotated[
        str,
        typer.Argument(help="Package release: dataset_id@version"),
    ],
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirm destructive delete (required)."),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Delete a package release. Org owner (or admin) only; requires --yes."""
    if not yes:
        exit_error("refusing to delete without --yes")
    with cli_error_boundary():
        summary = build_registry_list_commands().delete_package_release(
            ref, registry_url=registry_url
        )
    emit(summary)


@registry_app.command("set-visibility")
def registry_set_visibility_command(
    ref: Annotated[
        str,
        typer.Argument(help="Package release: dataset_id@version"),
    ],
    visibility: Annotated[
        str,
        typer.Option("--visibility", help="public | private"),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Set package release visibility after publish. Org owner (or admin) only."""
    if visibility not in {"public", "private"}:
        exit_error("visibility must be public or private")
    with cli_error_boundary():
        summary = build_registry_list_commands().set_package_visibility(
            ref, visibility=visibility, registry_url=registry_url
        )
    emit(summary)


@registry_app.command("set-description")
def registry_set_description_command(
    dataset_id: Annotated[
        str,
        typer.Argument(help="Package dataset_id (org/name)."),
    ],
    description: Annotated[
        str,
        typer.Option(
            "--description",
            help="Marketplace description (empty string clears the override).",
        ),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Set the marketplace description without re-uploading. Org owner (or admin) only."""
    with cli_error_boundary():
        summary = build_registry_list_commands().set_package_description(
            dataset_id,
            description=description,
            registry_url=registry_url,
        )
    emit(summary)


def register(app: typer.Typer) -> None:
    """Mount the ``registry`` sub-app (including org commands) onto the root app."""
    from ageval.cli import cmd_registry_orgs  # noqa: F401 — registers org-* commands

    app.add_typer(registry_app, name="registry")
