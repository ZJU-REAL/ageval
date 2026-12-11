"""Shared CLI error boundary and exit helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import NoReturn

import typer

from ageval.config.errors import ConfigError
from ageval.model.errors import ModelConfigError
from ageval.plugins.errors import PluginContractError


def exit_error(message: str, *, code: int = 2) -> NoReturn:
    """Echo *message* on stderr and exit with *code*."""
    typer.echo(message, err=True)
    raise typer.Exit(code=code)


@contextmanager
def cli_error_boundary(
    *,
    handle_os_error: bool = False,
    handle_runtime_config: bool = False,
) -> Iterator[None]:
    """Convert domain configuration/IO failures into stderr + exit code 2."""
    config_errors: tuple[type[Exception], ...] = (
        (ConfigError, ModelConfigError, PluginContractError)
        if handle_runtime_config
        else (ConfigError,)
    )
    try:
        yield
    except config_errors as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    except OSError as exc:
        if not handle_os_error:
            raise
        typer.echo(f"invalid_package: {exc}", err=True)
        raise typer.Exit(code=2) from exc
