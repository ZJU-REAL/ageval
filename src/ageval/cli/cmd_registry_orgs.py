"""CLI registry organization commands mounted onto ``registry_app``."""

from __future__ import annotations

from typing import Annotated

import typer

from ageval.application.composition import build_registry_org_commands
from ageval.cli.cmd_registry import registry_app
from ageval.cli.errors import cli_error_boundary
from ageval.cli.present import emit


@registry_app.command("org-create")
def registry_org_create(
    name: Annotated[str, typer.Argument(help="Org slug (lowercase).")],
    display_name: Annotated[
        str | None,
        typer.Option("--display-name", help="Optional display name."),
    ] = None,
    claimable: Annotated[
        bool,
        typer.Option("--claimable", help="Allow later claim as owner."),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Create an organization; caller becomes owner."""
    with cli_error_boundary():
        summary = build_registry_org_commands().create_org(
            name=name,
            display_name=display_name,
            is_claimable=claimable,
            registry_url=registry_url,
        )
    emit(summary)


@registry_app.command("org-list")
def registry_org_list(
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """List organizations the current user belongs to."""
    with cli_error_boundary():
        summary = build_registry_org_commands().list_orgs(registry_url=registry_url)
    emit(summary)


@registry_app.command("org-add-member")
def registry_org_add_member(
    org_id: Annotated[str, typer.Argument(help="Org slug.")],
    user: Annotated[str, typer.Argument(help="GitHub login to add.")],
    role: Annotated[
        str,
        typer.Option("--role", help="owner or member."),
    ] = "member",
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Add a member by GitHub login. Target need not be logged in."""
    with cli_error_boundary():
        summary = build_registry_org_commands().add_member(
            org_id=org_id,
            user_id=user,
            role=role,
            registry_url=registry_url,
        )
    emit(summary)


@registry_app.command("org-remove-member")
def registry_org_remove_member(
    org_id: Annotated[str, typer.Argument(help="Org slug.")],
    user: Annotated[str, typer.Argument(help="GitHub login to remove.")],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Remove a member by GitHub login. Target need not be logged in."""
    with cli_error_boundary():
        summary = build_registry_org_commands().remove_member(
            org_id=org_id,
            user_id=user,
            registry_url=registry_url,
        )
    emit(summary)


@registry_app.command("org-set-role")
def registry_org_set_role(
    org_id: Annotated[str, typer.Argument(help="Org slug.")],
    user: Annotated[str, typer.Argument(help="GitHub login to update.")],
    role: Annotated[
        str,
        typer.Option("--role", help="owner or member."),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Change an existing member's role. Target must already belong to the org."""
    with cli_error_boundary():
        summary = build_registry_org_commands().set_member_role(
            org_id=org_id,
            user_id=user,
            role=role,
            registry_url=registry_url,
        )
    emit(summary)


@registry_app.command("org-transfer")
def registry_org_transfer(
    org_id: Annotated[str, typer.Argument(help="Org slug.")],
    user: Annotated[str, typer.Argument(help="Existing member who becomes owner.")],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry URL."),
    ] = None,
) -> None:
    """Hand ownership to an existing member; caller becomes member."""
    with cli_error_boundary():
        summary = build_registry_org_commands().transfer(
            org_id=org_id,
            user_id=user,
            registry_url=registry_url,
        )
    emit(summary)
