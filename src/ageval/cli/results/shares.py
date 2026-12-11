"""CLI ``results share``, ``unshare``, and snapshot-share commands."""

from __future__ import annotations

from typing import Annotated

import typer

from ageval.application.composition import build_results_commands
from ageval.cli.errors import cli_error_boundary, exit_error
from ageval.cli.present import emit
from ageval.cli.results import results_app


def _validate_share_args(
    kind: str,
    share_org: list[str] | None,
    share_user: list[str] | None,
) -> None:
    if kind not in {"attempt", "suite"}:
        exit_error("kind must be attempt or suite")
    if not share_org and not share_user:
        exit_error("provide --share-org and/or --share-user")


@results_app.command("share")
def results_share_command(
    result_id: Annotated[
        str,
        typer.Argument(help="attempt run_id or suite_run_id."),
    ],
    kind: Annotated[
        str,
        typer.Option("--kind", help="attempt | suite"),
    ] = "attempt",
    share_org: Annotated[
        list[str] | None,
        typer.Option("--share-org", help="Share private result with org (repeatable)."),
    ] = None,
    share_user: Annotated[
        list[str] | None,
        typer.Option("--share-user", help="Share private result with user (repeatable)."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Share a private result with org(s) and/or user(s). Owner only."""
    _validate_share_args(kind, share_org, share_user)
    with cli_error_boundary():
        summary = build_results_commands().share_result(
            result_kind=kind,
            result_id=result_id,
            share_orgs=share_org or [],
            share_users=share_user or [],
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("unshare")
def results_unshare_command(
    result_id: Annotated[
        str,
        typer.Argument(help="attempt run_id or suite_run_id."),
    ],
    kind: Annotated[
        str,
        typer.Option("--kind", help="attempt | suite"),
    ] = "attempt",
    share_org: Annotated[
        list[str] | None,
        typer.Option("--share-org", help="Revoke share for org (repeatable)."),
    ] = None,
    share_user: Annotated[
        list[str] | None,
        typer.Option("--share-user", help="Revoke share for user (repeatable)."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Revoke a private result share. Owner only."""
    _validate_share_args(kind, share_org, share_user)
    with cli_error_boundary():
        summary = build_results_commands().unshare_result(
            result_kind=kind,
            result_id=result_id,
            share_orgs=share_org or [],
            share_users=share_user or [],
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("share-snapshot")
def results_share_snapshot_command(
    dataset: Annotated[
        str,
        typer.Argument(
            help="Local Dataset root with .ageval/suite-runs or .ageval/runs.",
        ),
    ],
    suite_run: Annotated[
        str | None,
        typer.Option(
            "--suite-run",
            help="Suite run id. Omit, and pass --run, to share one Attempt.",
        ),
    ] = None,
    run: Annotated[
        str | None,
        typer.Option(
            "--run",
            help="Share this one Attempt. With --suite-run, only that job.",
        ),
    ] = None,
    hub_url: Annotated[
        str | None,
        typer.Option(
            "--hub-url",
            help=(
                "Hub origin for the /s/{token} link. Else AGEVAL_HUB_URL, else the registry origin."
            ),
        ),
    ] = None,
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Keep updating this same /s/{token} link when a job finishes.",
        ),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Upload a read-only snapshot and print its Hub link.

    ``--suite-run`` shares that suite. ``--run`` shares one Attempt.
    Both together share that one job inside the suite.
    ``--live`` follows the whole suite and patches the same token.
    Does not change suite visibility, result_shares, or board_listed.
    """
    suite_id = (suite_run or "").strip()
    run_id = (run or "").strip()
    if not suite_id and not run_id:
        exit_error("invalid_request: pass --suite-run or --run (share-snapshot)")
    with cli_error_boundary():
        summary = build_results_commands().share_snapshot(
            dataset,
            suite_run_id=suite_id or run_id,
            run_id=run_id or None,
            hub_url=hub_url,
            registry_url=registry_url,
            live=live,
        )
    emit(summary)


@results_app.command("revoke-snapshot")
def results_revoke_snapshot_command(
    token: Annotated[
        str,
        typer.Argument(help="Snapshot token or https://hub/s/{token} URL."),
    ],
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Delete a snapshot share. Local suite files stay in place. Owner only."""
    with cli_error_boundary():
        summary = build_results_commands().revoke_snapshot(
            token,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("sync-snapshot")
def results_sync_snapshot_command(
    dataset: Annotated[
        str,
        typer.Argument(help="Local Dataset root with the live share sidecar."),
    ],
    suite_run: Annotated[
        str,
        typer.Option("--suite-run", help="Suite run id bound by share-snapshot --live."),
    ],
    heartbeat: Annotated[
        bool,
        typer.Option("--heartbeat", help="Send counts and status only."),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Patch the live share for this suite. The token stays the same."""
    suite_id = suite_run.strip()
    if not suite_id:
        exit_error("invalid_request: pass --suite-run (sync-snapshot)")
    with cli_error_boundary():
        summary = build_results_commands().sync_snapshot(
            dataset,
            suite_run_id=suite_id,
            include_files=not heartbeat,
            registry_url=registry_url,
        )
    emit(summary)
