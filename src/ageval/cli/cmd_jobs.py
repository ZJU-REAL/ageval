"""CLI local Jobs commands (delete on-disk evidence; no Registry)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_compose_suite_command, build_local_jobs_commands
from ageval.cli.errors import cli_error_boundary, exit_error
from ageval.cli.present import emit

jobs_app = typer.Typer(
    name="jobs",
    help="Local Jobs under a Dataset root (no Registry).",
    no_args_is_help=True,
    add_completion=False,
)


@jobs_app.command("list")
def jobs_list_command(
    dataset: Annotated[
        Path,
        typer.Argument(help="Dataset root (ageval.dataset/1) whose Jobs to list."),
    ],
) -> None:
    """List the Jobs already on disk under a Dataset root."""
    summary = build_local_jobs_commands().list_jobs(dataset)
    emit(summary)


@jobs_app.command("delete")
def jobs_delete_command(
    local: Annotated[
        Path,
        typer.Option("--local", help="Local Dataset root (ageval.dataset/1)."),
    ],
    job: Annotated[
        str,
        typer.Option("--job", help="Job id: suite_run_id or unclaimed single run_id."),
    ],
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirm destructive delete (required)."),
    ] = False,
) -> None:
    """Delete a local Job tree. Suite delete always cascades Attempts."""
    cmds = build_local_jobs_commands()
    if not yes:
        with cli_error_boundary():
            preview = cmds.preview_delete_job(local, job_id=job)
        emit(preview)
        exit_error("refusing to delete without --yes")
    with cli_error_boundary():
        summary = cmds.delete_job(local, job_id=job, yes=True)
    emit(summary)


@jobs_app.command("compose-suite")
def jobs_compose_suite_command(
    dataset: Annotated[
        Path,
        typer.Argument(help="Dataset root (ageval.dataset/1) holding the Attempts."),
    ],
    run: Annotated[
        list[str] | None,
        typer.Option("--run", help="Attempt run_id to include; repeatable. Omit to scan all."),
    ] = None,
    task: Annotated[
        list[str] | None,
        typer.Option("--task", help="Keep only these task ids; repeatable."),
    ] = None,
    status: Annotated[
        list[str] | None,
        typer.Option("--status", help="Keep only these statuses (PASS/FAIL/ERROR); repeatable."),
    ] = None,
    suite_run: Annotated[
        str | None,
        typer.Option("--suite-run", help="Explicit suite_run_id (default: new 8-hex id)."),
    ] = None,
    n_attempts: Annotated[
        int | None,
        typer.Option("--n-attempts", "-k", help="Always-k slot budget (default: max per task)."),
    ] = None,
    profiles: Annotated[
        Path | None,
        typer.Option("--profiles", help="Alternate profiles.yaml for the config fingerprint."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report the plan; write nothing."),
    ] = False,
) -> None:
    """Compose a suite-run from existing sealed Attempts. No Agent re-run."""
    with cli_error_boundary():
        out = build_compose_suite_command()(
            dataset,
            run_ids=run,
            task_ids=task,
            statuses=status,
            suite_run_id=suite_run,
            n_attempts=n_attempts,
            profiles_path=profiles,
            dry_run=dry_run,
        )
    emit(out)


def register(app: typer.Typer) -> None:
    """Mount the ``jobs`` sub-app onto the root Typer app."""
    app.add_typer(jobs_app, name="jobs")
