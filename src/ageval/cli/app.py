"""Root Typer application shared by top-level CLI command modules."""

from __future__ import annotations

import typer

app = typer.Typer(
    name="ageval",
    help=(
        "ageval — agent evaluation runtime.\n\n"
        "CLI path arguments are dataset roots (`ageval.dataset/1`). "
        "Use `--task <id>` to select a member under `tasks/<id>/task.yaml`. "
        "List members with `ageval tasks <dataset>`."
    ),
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
