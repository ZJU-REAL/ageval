"""Production composition root.

Every concrete adapter the public CLI needs is wired here and nowhere else.
Domain modules must not construct platform objects or global singletons at
import time, and the CLI must not import anything but this module.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ageval.application.cli_run import (
    CliRunService as CliRunService,
)
from ageval.application.cli_run import (
    RunDeps,
)
from ageval.application.cli_run import (
    RunHooks as RunHooks,
)
from ageval.application.cli_run import (
    RunOutcome as RunOutcome,
)
from ageval.application.cli_run import (
    RunRequest as RunRequest,
)
from ageval.application.load_and_lock import ConfigCore
from ageval.application.lock import LockCommand
from ageval.config.package_fs import LocalPackageReader
from ageval.plugins.capabilities import DeclarationCapabilityCatalog


def build_config_core() -> ConfigCore:
    """Assemble Config Core with the production package reader."""
    return ConfigCore(package_reader=LocalPackageReader())


def build_declaration_catalog() -> DeclarationCapabilityCatalog:
    """Declaration-only catalog used at lock time.

    A positive answer means "Config recognizes this declaration", never "the
    adapter is implemented and ready".
    """
    return DeclarationCapabilityCatalog()


def build_lock_command() -> LockCommand:
    """Wire the production ``ageval lock`` use case."""
    return LockCommand(
        config_core=build_config_core(),
        capabilities=build_declaration_catalog(),
    )


def build_override_parser() -> Callable[[list[str]], dict[str, Any]]:
    """Parse ``--set`` rows into an allowlisted pointer → value mapping."""
    from ageval.config.overrides import parse_set_override

    def _parse(rows: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for row in rows:
            pointer, value = parse_set_override(row)
            out[pointer] = value
        return out

    return _parse


def build_run_attempt() -> Callable[..., Any]:
    """Wire the production ``ageval run`` use case (one foreground Attempt)."""
    from ageval.application.run import run_attempt

    return run_attempt


def build_cli_run_service(
    *,
    run_attempt: Callable[..., Any] | None = None,
    probe_attempt: Callable[..., Any] | None = None,
    dataset_checkout: Callable[..., Any] | None = None,
    resolve_agent_specs: Callable[..., Any] | None = None,
    suite_runner: Any = None,
) -> CliRunService:
    """Wire the production ``ageval run`` orchestration service."""
    return CliRunService(
        deps=RunDeps(
            run_attempt=run_attempt or build_run_attempt(),
            probe_attempt=probe_attempt or build_probe_attempt(),
            dataset_checkout=dataset_checkout or build_dataset_checkout(),
            resolve_agent_specs=resolve_agent_specs or build_agent_projection(),
            suite_runner=suite_runner or build_suite_runner(),
        )
    )


def build_regrade_attempts() -> Callable[..., Any]:
    """Wire ``ageval results regrade``: a new Attempt that evaluates only."""
    from ageval.application.regrade import regrade_attempts

    return regrade_attempts


def build_list_checkpoints() -> Callable[..., Any]:
    """Wire ``ageval checkpoints``: classify retained cuts, start nothing."""
    from ageval.application.checkpoints import list_checkpoints

    return list_checkpoints


def build_replay_attempt() -> Callable[..., Any]:
    """Wire ``ageval replay``: a new Attempt that re-executes retained terminal actions."""
    from ageval.application.replay import run_replay

    return run_replay


def build_fork_request(source_attempt_id: str, checkpoint_seq: int, model: str) -> Any:
    """Wire one fork request from CLI flags. The harness stays the source harness."""
    from ageval.application.fork import ForkRequest

    return ForkRequest(
        source_attempt_id=source_attempt_id,
        checkpoint_seq=checkpoint_seq,
        model=model,
    )


def build_probe_attempt() -> Callable[..., Any]:
    """Wire ``ageval run --probe``: lock plus preflight, and nothing else."""
    from ageval.application.run import probe_attempt

    return probe_attempt


def build_campaign_runner() -> Callable[..., Any]:
    """Wire the production ``ageval campaign`` use case."""
    from ageval.application.campaign import run_campaign

    return run_campaign


def build_suite_runner() -> Any:
    """Suite plan / execute / cancel / locator helpers."""
    from ageval.application.suite import suite_run

    return suite_run


def build_compose_suite_command() -> Callable[..., Any]:
    """Wire ``ageval jobs compose``: build a suite-run from sealed local Attempts."""
    from ageval.application.suite.compose import compose_suite_from_attempts

    return compose_suite_from_attempts


def build_results_commands() -> Any:
    """Attempt and suite result upload / get / list / share / delete / attach / inbox."""
    from ageval.application.registry_ops.results_command import ResultsCommands

    return ResultsCommands(client_factory=build_registry_client)


def build_analyze_command() -> Any:
    """Wire ``ageval results analyze`` (post-run stats / hack / review)."""
    from ageval.application.analysis.command import AnalyzeCommand

    return AnalyzeCommand()


def build_local_jobs_commands() -> Any:
    """Local Job list / get / overlay / delete for Viewer / ``ageval jobs`` (no Registry)."""
    from ageval.application.local_jobs import LocalJobsCommands

    return LocalJobsCommands()


def build_registry_list_commands() -> Any:
    """Package list/show/delete/visibility and local cache helpers."""
    from ageval.application.registry_ops.registry_list_command import RegistryListCommands

    return RegistryListCommands(client_factory=build_registry_client)


def build_registry_org_commands() -> Any:
    """Org create / list / add-member / remove-member."""
    from ageval.application.registry_ops.registry_org_command import RegistryOrgCommands

    return RegistryOrgCommands(client_factory=build_registry_client)


def build_publish_command() -> Any:
    from ageval.application.registry_ops.publish_command import PublishCommand

    return PublishCommand(client_factory=build_registry_client)


def build_prepare_command() -> Callable[..., Any]:
    """Wire ``ageval prepare``: resolve a Dataset and run preparation."""
    from ageval.application.prepare import prepare_dataset_command

    return prepare_dataset_command


def build_dataset_checkout() -> Callable[..., Any]:
    """Hub ref + ``--dir`` → local dataset root (fetch if missing)."""
    from ageval.registry.resolve import checkout_dataset

    return checkout_dataset


def build_login_command() -> Any:
    from ageval.application.registry_ops.login_command import LoginCommand

    return LoginCommand(client_factory=build_registry_client)


def build_plugin_commands() -> Any:
    from ageval.application.plugin_ops.plugin_install_remote import PluginInstallCommand
    from ageval.application.plugin_ops.plugin_publish import PluginPublishCommand

    install = PluginInstallCommand(client_factory=build_registry_client)
    publish = PluginPublishCommand(client_factory=build_registry_client)
    return type(
        "PluginCommands",
        (),
        {
            "install_plugin_from_registry": install.install_plugin_from_registry,
            "fetch_latest_plugin": install.fetch_latest_plugin,
            "cleanup_plugin_tmp": install._cleanup_tmp,
            "publish_plugin": publish.publish_plugin,
        },
    )()


def build_agent_projection() -> Callable[..., Any]:
    """``--agent`` specs (+ optional ``--model``) → synthesized job document path."""
    from ageval.application.agent_ops.resolve import resolve_agent_specs

    return resolve_agent_specs


def build_agent_commands() -> Any:
    from ageval.application.agent_ops.install_remote import AgentInstallCommand
    from ageval.application.agent_ops.publish import AgentPublishCommand
    from ageval.application.plugin_ops.plugin_install_remote import PluginInstallCommand

    plugin_install = PluginInstallCommand(client_factory=build_registry_client)
    install = AgentInstallCommand(
        client_factory=build_registry_client,
        hub_fetch=plugin_install.fetch_latest_plugin,
        cleanup_plugin_tmp=plugin_install._cleanup_tmp,
    )
    publish = AgentPublishCommand(client_factory=build_registry_client)
    return type(
        "AgentCommands",
        (),
        {
            "install_agent_from_path": install.install_agent_from_path,
            "install_agent_from_registry": install.install_agent_from_registry,
            "cleanup_agent_tmp": install.cleanup_tmp,
            "publish_agent": publish.publish_agent,
        },
    )()


def build_registry_client(
    *,
    registry_url: str | None = None,
    token: str | None = None,
    require_token: bool = True,
    accept_results_url: bool = False,
) -> Any:
    from ageval.application.registry_ops.client import build_registry_client as _build

    return _build(
        registry_url=registry_url,
        token=token,
        require_token=require_token,
        accept_results_url=accept_results_url,
    )
