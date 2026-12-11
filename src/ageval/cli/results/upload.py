"""CLI ``results upload``, ``upload-suite``, and ``export-profiles`` commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_results_commands
from ageval.cli.errors import cli_error_boundary, exit_error
from ageval.cli.present import emit
from ageval.cli.results import results_app


@results_app.command("upload")
def results_upload_command(
    dataset: Annotated[
        Path,
        typer.Argument(help="Local Dataset root containing .ageval/runs/<run_id>."),
    ],
    run: Annotated[
        str,
        typer.Option("--run", help="Attempt run_id under .ageval/runs/."),
    ],
    public: Annotated[
        bool,
        typer.Option("--public", help="Create a public result (default: private)."),
    ] = False,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Overwrite same run_id if you own it (default: conflict 409).",
        ),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Upload a sealed Attempt directory to the results store."""
    with cli_error_boundary(handle_os_error=True):
        summary = build_results_commands().upload_attempt_result(
            dataset,
            run_id=run,
            public=public,
            replace=replace,
            registry_url=registry_url,
        )
    emit(summary)


@results_app.command("upload-suite")
def results_upload_suite_command(
    dataset: Annotated[
        str,
        typer.Argument(
            help=(
                "Dataset root path or registry ref "
                "(<dataset_id>@<version> | <dataset_id>@sha256:<digest>) "
                "containing .ageval/suite-runs/<id>."
            ),
        ),
    ],
    suite_run: Annotated[
        str,
        typer.Option("--suite-run", help="Suite run id under .ageval/suite-runs/."),
    ],
    public: Annotated[
        bool,
        typer.Option("--public", help="Create a public suite result (default: private)."),
    ] = False,
    agent: Annotated[
        str,
        typer.Option("--agent", help="Optional agent label for leaderboard meta."),
    ] = "",
    model: Annotated[
        str,
        typer.Option("--model", help="Optional model label for leaderboard meta."),
    ] = "",
    with_attempts: Annotated[
        bool,
        typer.Option(
            "--with-attempts",
            help=(
                "Also upload each local .ageval/runs/<run_id> from suite task_refs "
                "(full Attempt evidence; optional, for Hub Jobs deep-link)."
            ),
        ),
    ] = False,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Overwrite same suite_run_id if you own it (default: conflict 409).",
        ),
    ] = False,
    task: Annotated[
        str | None,
        typer.Option(
            "--task",
            help=(
                "Append one local slot onto an already-uploaded suite "
                "(current + previous[]). Not whole-row --replace."
            ),
        ),
    ] = None,
    run: Annotated[
        str | None,
        typer.Option(
            "--run",
            help="Attempt run_id to attach (default: local current for --task).",
        ),
    ] = None,
    attempt_index: Annotated[
        int,
        typer.Option(
            "--attempt-index",
            help="Always-k slot index to append (default 0). Only with --task.",
        ),
    ] = 0,
    registry_url: Annotated[
        str | None,
        typer.Option("--registry-url", help="Override registry / results URL."),
    ] = None,
) -> None:
    """Upload a suite/job result row (metrics + task refs; no suite PASS)."""
    task_id = task.strip() if task and str(task).strip() else None
    if task_id:
        if replace:
            exit_error("invalid_request: slot append must not use --replace (--replace)")
        if attempt_index < 0:
            exit_error("invalid_override: attempt-index must be an integer ≥ 0 (--attempt-index)")
    elif run:
        exit_error("invalid_request: --run requires --task (slot append) (--run)")

    cmds = build_results_commands()
    with cli_error_boundary(handle_os_error=True):
        if task_id:
            summary = cmds.append_suite_slot_result(
                dataset,
                suite_run_id=suite_run,
                task_id=task_id,
                run_id=run,
                attempt_index=attempt_index,
                public=public,
                with_attempts=with_attempts,
                registry_url=registry_url,
            )
        else:
            summary = cmds.upload_suite_result(
                dataset,
                suite_run_id=suite_run,
                public=public,
                agent_label=agent,
                model_label=model,
                with_attempts=with_attempts,
                replace=replace,
                registry_url=registry_url,
            )
    emit(summary)


@results_app.command("export-profiles")
def results_export_profiles_command(
    suite_run_id: Annotated[
        str,
        typer.Argument(help="Suite run id (registry or local) with job_overlay."),
    ],
    out: Annotated[
        Path,
        typer.Option(
            "--out",
            help="Write re-runnable profiles.yaml here (ageval.profiles/1).",
        ),
    ] = Path("profiles.from-suite.yaml"),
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
    """Export suite job_overlay as profiles.yaml for re-run (#59).

    Secrets are never included — only env locator names. Fill Dataset .env
    locally, then: ageval run <db> --profiles <out>.
    """
    with cli_error_boundary(handle_os_error=True):
        summary = build_results_commands().export_suite_profiles(
            suite_run_id,
            out=out,
            local=local,
            registry_url=registry_url,
        )
    emit(summary)
