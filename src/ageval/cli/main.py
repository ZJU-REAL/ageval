"""Public CLI entrypoint (``ageval`` console script).

This module maps argv → use case → stdout/stderr/exit code. It must not
implement Config merge, path validation, digests, or orchestration itself, and
command implementations only reach the domain through
``ageval.application.composition``.
"""

from __future__ import annotations

import sys
from typing import Annotated

import typer

from ageval.cli import (
    cmd_agent,
    cmd_cache,
    cmd_campaign,  # noqa: F401
    cmd_campaign_run,  # noqa: F401
    cmd_cancel,  # noqa: F401
    cmd_checkpoints,  # noqa: F401
    cmd_evidence_status,  # noqa: F401
    cmd_executors_publish_login,  # noqa: F401
    cmd_jobs,
    cmd_plugin,
    cmd_preempt,  # noqa: F401
    cmd_registry,
    cmd_replay,  # noqa: F401
    cmd_view_tasks_lock,  # noqa: F401
)
from ageval.cli import (
    results as cli_results,
)
from ageval.cli.app import app as app
from ageval.cli.version import version_callback


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show package version and exit.",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Global options (``-h`` / ``--help``, ``-V`` / ``--version``)."""
    del version  # handled by eager callback


cmd_plugin.register(app)
cmd_agent.register(app)
cmd_registry.register(app)
cmd_cache.register(app)
cli_results.register(app)
cmd_jobs.register(app)


def main() -> None:
    """Programmatic entry used by tests that invoke the module directly."""
    app(prog_name="ageval")


if __name__ == "__main__":
    main()
    sys.exit(0)
