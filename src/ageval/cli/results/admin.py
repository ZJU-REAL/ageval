"""CLI ``results`` admin commands: delete, visibility, attach-agent, request/inbox/decide."""

from __future__ import annotations

from typing import Annotated

import typer

from ageval.application.composition import build_results_commands
from ageval.cli.errors import cli_error_boundary, exit_error
from ageval.cli.present import emit
from ageval.cli.results import results_app


@results_app.command("delete")
def results_delete_command(
    result_id: Annotated[
        str,
        typer.Argument(help="attempt run_id or suite_run_id."),
    ],
    kind: Annotated[
        str,
        typer.Option("--kind", help="attempt | suite"),
    ] = "attempt",
    with_attempts: Annotated[
        bool,
        typer.Option(
            "--with-attempts",
            help="When deleting a suite, also delete linked attempt results (same owner).",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirm destructive delete (required)."),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Delete an owned attempt or suite result. Requires --yes."""
    if kind not in {"attempt", "suite"}:
        exit_error("kind must be attempt or suite")
    if not yes:
        exit_error("refusing to delete without --yes")
    with cli_error_boundary():
        summary = build_results_commands().delete_result(
            result_kind=kind,
            result_id=result_id,
            with_attempts=with_attempts,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("set-visibility")
def results_set_visibility_command(
    result_id: Annotated[
        str,
        typer.Argument(help="attempt run_id or suite_run_id."),
    ],
    visibility: Annotated[
        str,
        typer.Option("--visibility", help="public | private"),
    ],
    kind: Annotated[
        str,
        typer.Option("--kind", help="attempt | suite"),
    ] = "attempt",
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Set visibility of an owned attempt or suite result after upload."""
    if kind not in {"attempt", "suite"}:
        exit_error("kind must be attempt or suite")
    if visibility not in {"public", "private"}:
        exit_error("visibility must be public or private")
    with cli_error_boundary():
        summary = build_results_commands().set_result_visibility(
            result_kind=kind,
            result_id=result_id,
            visibility=visibility,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("attach-agent")
def results_attach_agent_command(
    suite_run: Annotated[
        str,
        typer.Option("--suite-run", help="Uploaded suite_run_id on the Registry."),
    ],
    agent: Annotated[
        str,
        typer.Option(
            "--agent",
            help="Published org/name@version (optional role= prefix, like run --agent).",
        ),
    ],
    role: Annotated[
        str | None,
        typer.Option("--role", help="Attach one overlay role only."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Stamp a published agent_ref onto a stored suite overlay after upload."""
    with cli_error_boundary():
        summary = build_results_commands().attach_suite_agent(
            suite_run_id=suite_run,
            agent=agent,
            role=role,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("request")
def results_request_command(
    kind: Annotated[
        str,
        typer.Option("--kind", help="leaderboard_list | agent_performance"),
    ],
    suite_run: Annotated[
        str,
        typer.Option("--suite-run", help="Uploaded suite_run_id."),
    ],
    agent: Annotated[
        str | None,
        typer.Option("--agent", help="Published org/name@version (performance kind)."),
    ] = None,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Apply for Public board listing or Agent Performance consent."""
    with cli_error_boundary():
        summary = build_results_commands().apply_request(
            kind=kind,
            suite_run_id=suite_run,
            agent=agent,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("inbox")
def results_inbox_command(
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """List pending listing and Performance requests this caller can decide."""
    with cli_error_boundary():
        summary = build_results_commands().list_inbox(registry_url=registry_url)
    emit(summary)


@results_app.command("decide")
def results_decide_command(
    request_id: Annotated[
        list[str] | None,
        typer.Option("--id", help="Request id (repeatable)."),
    ] = None,
    action: Annotated[
        str,
        typer.Option("--action", help="approve | reject"),
    ] = "approve",
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Approve or reject pending Inbox requests (same use case as Hub)."""
    with cli_error_boundary():
        summary = build_results_commands().decide_requests(
            ids=request_id or [],
            action=action,
            registry_url=registry_url,
        )
    emit(summary)
