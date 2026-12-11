"""CLI cancel command (upload goes through ``ageval results upload``)."""

from __future__ import annotations

import os
import signal
from pathlib import Path
from typing import Annotated

import typer

from ageval.application.composition import build_suite_runner
from ageval.cli.app import app
from ageval.cli.present import emit
from ageval.control.store import ControlStore


def _signal_pid(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


@app.command("cancel")
def cancel_command(
    run_id: Annotated[
        str,
        typer.Argument(help="Run id or suite_run_id (8-hex suite id or attempt run id)."),
    ],
    store: Annotated[
        Path | None,
        typer.Option("--store", help="ControlStore sqlite path (default .ageval/control.db)."),
    ] = None,
    dataset: Annotated[
        Path | None,
        typer.Option(
            "--dataset",
            help=(
                "Dataset root for suite cancel when ControlStore has no record "
                "(writes suite-runs/<id>/cancel.requested)."
            ),
        ),
    ] = None,
) -> None:
    """Cancel a durable Run or suite job.

    Suite: writes ``cancel.requested`` so no new units start; SIGTERM stored
    pid when present. Single Run: ControlStore cancel.
    """
    suite_runner = build_suite_runner()
    path = store or (Path.cwd() / ".ageval" / "control.db")
    cs = ControlStore(path)
    rec = cs.get(run_id)
    payload: dict[str, object] = dict((rec or {}).get("payload") or {})
    kind = str(payload.get("kind") or "")
    db_root = dataset or (
        Path(str(payload["dataset_root"])) if payload.get("dataset_root") else None
    )
    is_suite = suite_runner.is_suite_run_locator(run_id, dataset_root=db_root, control_kind=kind)

    cancel_file = (
        str(suite_runner.request_suite_cancel(db_root, run_id))
        if is_suite and db_root is not None
        else None
    )

    if rec is None and not is_suite:
        emit({"ok": False, "error": "unknown_run", "run_id": run_id})
        raise typer.Exit(code=2)
    if rec is None and is_suite and cancel_file is None:
        emit(
            {
                "ok": False,
                "error": "unknown_suite",
                "run_id": run_id,
                "hint": "pass --dataset <root> or cancel while suite is registered",
            }
        )
        raise typer.Exit(code=2)

    killed = _signal_pid(payload.get("pid"))
    version = (
        cs.put(
            run_id,
            status="cancelled",
            owner=str((rec or {}).get("owner") or "cli"),
            payload={
                **payload,
                "kind": "suite" if is_suite else payload.get("kind") or "run",
                "cancel_requested": True,
                "sigterm_sent": killed,
                "cancel_file": cancel_file,
            },
        )
        if rec is not None or is_suite
        else None
    )
    emit(
        {
            "ok": True,
            "run_id": run_id,
            "status": "cancelled",
            "kind": "suite" if is_suite else "run",
            "version": version,
            "sigterm_sent": killed,
            "cancel_file": cancel_file,
        }
    )
