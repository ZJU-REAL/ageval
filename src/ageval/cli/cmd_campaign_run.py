"""Thin Typer shell for ``ageval run``; orchestration is wired via the composition root."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

import typer

from ageval.application.composition import (
    RunHooks,
    RunOutcome,
    RunRequest,
    build_cli_run_service,
    build_dataset_checkout,
    build_run_attempt,
)
from ageval.cli.app import app
from ageval.cli.cmd_agent import AGENT_OPTION_HELP, MODEL_OPTION_HELP
from ageval.cli.errors import cli_error_boundary
from ageval.cli.present import emit
from ageval.cli.run_help import RUN_HELP
from ageval.cli.run_output import (
    AttemptSpinner,
    RunProgress,
    dataset_label,
    dump_json,
    format_attempt_recap,
    format_duration_ms,
    format_suite_recap,
    print_human,
    use_json_stdout,
    use_progress_bar,
    write_result_file,
)


@contextmanager
def _open_attempt_progress(
    task_id: str,
) -> Iterator[tuple[Callable[..., None] | None, Callable[..., None] | None]]:
    spinner = AttemptSpinner(task_id=task_id)
    with spinner:
        yield spinner.phase, spinner.stall


@contextmanager
def _open_suite_progress(plan: Any) -> Iterator[Callable[..., None] | None]:
    progress = RunProgress(
        suite_run_id=plan.suite_run_id,
        dataset_label=dataset_label(plan.dataset_id, plan.dataset_version),
        use_bar=use_progress_bar(),
        task_ids=list(plan.task_ids),
        n_attempts=plan.n_attempts,
    )
    try:
        yield progress.handle
    finally:
        progress.close()


def _render_outcome(
    outcome: RunOutcome,
    *,
    json_out: bool,
    result_file: Path | None,
) -> None:
    if outcome.kind == "probe":
        emit(outcome.summary)
        return
    if result_file is not None:
        write_result_file(outcome.summary, result_file)
    if use_json_stdout(force_json=json_out):
        dump_json(outcome.summary)
        return
    if outcome.kind == "attempt":
        assert outcome.task_id is not None and outcome.dataset_root is not None
        print_human(
            format_attempt_recap(
                outcome.summary,
                task_id=outcome.task_id,
                dataset_root=outcome.dataset_root,
                duration=format_duration_ms(outcome.elapsed_ms),
                dataset_id=outcome.dataset_id or "",
                dataset_version=outcome.dataset_version or "",
            )
        )
        return
    assert outcome.dataset_root is not None
    print_human(format_suite_recap(outcome.summary, dataset_root=outcome.dataset_root))


@app.command("run")
def run_command(
    package: Annotated[str, typer.Argument(help=RUN_HELP["package"])],
    task: Annotated[list[str] | None, typer.Option("--task", help=RUN_HELP["task"])] = None,
    max_concurrent_tasks: Annotated[
        int | None,
        typer.Option("--max-concurrent-tasks", help=RUN_HELP["max_concurrent_tasks"]),
    ] = None,
    max_tasks: Annotated[
        int | None, typer.Option("--max-tasks", help=RUN_HELP["max_tasks"])
    ] = None,
    n_attempts: Annotated[
        int | None, typer.Option("--n-attempts", "-k", help=RUN_HELP["n_attempts"])
    ] = None,
    resume_attempt: Annotated[
        str | None, typer.Option("--resume", help=RUN_HELP["resume_attempt"])
    ] = None,
    fork_attempt: Annotated[
        str | None, typer.Option("--fork", help=RUN_HELP["fork_attempt"])
    ] = None,
    checkpoint: Annotated[
        int | None, typer.Option("--checkpoint", help=RUN_HELP["checkpoint"])
    ] = None,
    resume_suite: Annotated[
        str | None, typer.Option("--resume-suite", help=RUN_HELP["resume_suite"])
    ] = None,
    replace_slot: Annotated[
        bool, typer.Option("--replace-slot", help=RUN_HELP["replace_slot"])
    ] = False,
    retry_errors: Annotated[
        bool, typer.Option("--retry-errors", help=RUN_HELP["retry_errors"])
    ] = False,
    attempt_index: Annotated[
        int | None, typer.Option("--attempt-index", help=RUN_HELP["attempt_index"])
    ] = None,
    set_overrides: Annotated[
        list[str] | None, typer.Option("--set", help=RUN_HELP["set_overrides"])
    ] = None,
    profiles: Annotated[Path | None, typer.Option("--profiles", help=RUN_HELP["profiles"])] = None,
    agent: Annotated[list[str] | None, typer.Option("--agent", help=AGENT_OPTION_HELP)] = None,
    model: Annotated[str | None, typer.Option("--model", help=MODEL_OPTION_HELP)] = None,
    allow_prepare: Annotated[
        bool, typer.Option("--allow-prepare", help=RUN_HELP["allow_prepare"])
    ] = False,
    layout: Annotated[str, typer.Option("--layout", help=RUN_HELP["layout"])] = "ageval",
    oracle: Annotated[bool, typer.Option("--oracle", help=RUN_HELP["oracle"])] = False,
    probe: Annotated[bool, typer.Option("--probe", help=RUN_HELP["probe"])] = False,
    keep_workspace: Annotated[
        bool, typer.Option("--keep-workspace", help=RUN_HELP["keep_workspace"])
    ] = False,
    keep_recovery_state: Annotated[
        bool | None,
        typer.Option(
            "--keep-recovery-state/--no-keep-recovery-state",
            help=RUN_HELP["keep_recovery_state"],
        ),
    ] = None,
    keep_vendor_raw: Annotated[
        bool, typer.Option("--keep-vendor-raw", help=RUN_HELP["keep_vendor_raw"])
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", help=RUN_HELP["json_out"])] = False,
    result_file: Annotated[
        Path | None, typer.Option("--result-file", help=RUN_HELP["result_file"])
    ] = None,
    install_dir: Annotated[Path | None, typer.Option("--dir", help=RUN_HELP["install_dir"])] = None,
) -> None:
    """Run one member or a full Dataset suite (Application-layer task_id axis)."""
    request = RunRequest(
        package=package,
        tasks=tuple(task or ()),
        max_concurrent_tasks=max_concurrent_tasks,
        max_tasks=max_tasks,
        n_attempts=n_attempts,
        resume_attempt=resume_attempt,
        fork_attempt=fork_attempt,
        checkpoint=checkpoint,
        resume_suite=resume_suite,
        replace_slot=replace_slot,
        retry_errors=retry_errors,
        attempt_index=attempt_index,
        set_overrides=tuple(set_overrides or ()),
        profiles=profiles,
        agent=tuple(agent or ()),
        model=model,
        allow_prepare=allow_prepare,
        layout=layout,
        oracle=oracle,
        probe=probe,
        keep_workspace=keep_workspace,
        keep_recovery_state=keep_recovery_state,
        keep_vendor_raw=keep_vendor_raw,
        install_dir=install_dir,
    )
    service = build_cli_run_service(
        run_attempt=build_run_attempt(),
        dataset_checkout=build_dataset_checkout(),
    )
    hooks = RunHooks(
        open_attempt_progress=_open_attempt_progress,
        open_suite_progress=_open_suite_progress,
    )
    try:
        with cli_error_boundary(handle_runtime_config=True):
            outcome = asyncio.run(service.execute(request, hooks=hooks))
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"runtime_error: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    _render_outcome(outcome, json_out=json_out, result_file=result_file)
    raise typer.Exit(code=outcome.exit_code)
