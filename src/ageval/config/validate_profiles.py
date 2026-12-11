"""Profile, ACP entry, and credential routing validation for ``ageval.task/1``."""

from __future__ import annotations

import re
from collections.abc import Mapping

from ageval.config.capabilities import CapabilityCatalog
from ageval.config.checks import require_agent_profiles_list
from ageval.config.env_refs import is_http_url, is_locator_name
from ageval.config.errors import (
    ERROR_INVALID_SCHEMA,
    ERROR_UNSUPPORTED_CAPABILITY,
    ConfigError,
)
from ageval.config.profile_inspect import plugin_row_options
from ageval.config.schema_types import OPTIONS_DENYLIST

_API_KEY_LOCATOR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_task_profiles(
    doc: Mapping[str, object],
    *,
    capabilities: CapabilityCatalog,
) -> set[str]:
    """Validate merged ``agent_profiles`` rows and return their role ids."""
    ensure = getattr(capabilities, "ensure_acp_registry", None)
    if callable(ensure):
        ensure()
    profiles = require_agent_profiles_list(doc.get("agent_profiles") or [])
    profile_ids: set[str] = set()
    for idx, profile in enumerate(profiles):
        loc = f"/agent_profiles/{idx}"
        if not isinstance(profile, dict):
            raise ConfigError(ERROR_INVALID_SCHEMA, "profile must be a mapping", location=loc)
        pid = profile.get("id")
        if not isinstance(pid, str) or not pid:
            raise ConfigError(ERROR_INVALID_SCHEMA, "profile.id required", location=f"{loc}/id")
        if pid in profile_ids:
            raise ConfigError(
                ERROR_INVALID_SCHEMA, f"duplicate profile id: {pid}", location=f"{loc}/id"
            )
        profile_ids.add(pid)
        executor = profile.get("executor")
        if not isinstance(executor, str) or not executor.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile.executor required (bound from the job document)",
                location=f"{loc}/executor",
            )
        if executor == "acp":
            validate_acp_profile(profile, loc=loc, capabilities=capabilities)
        validate_profile_routing(profile, loc=loc)
    return profile_ids


def validate_acp_profile(
    profile: Mapping[str, object],
    *,
    loc: str,
    capabilities: CapabilityCatalog,
) -> None:
    """``executor: acp`` needs a known ``options.entry`` and no recipe overrides."""
    options = plugin_row_options(profile, "acp")
    entry = options["entry"] if "entry" in options else None  # noqa: SIM401
    if not isinstance(entry, str) or not entry.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "executor acp requires options.entry",
            location=f"{loc}/options/entry",
        )
    for forbidden in sorted(OPTIONS_DENYLIST):
        if forbidden in options:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"options.{forbidden} belongs to the entry registry, not the job",
                location=f"{loc}/options/{forbidden}",
            )
    if not capabilities.supports_acp_entry(entry.strip()):
        raise ConfigError(
            ERROR_UNSUPPORTED_CAPABILITY,
            f"unknown acp entry: {entry!r}",
            location=f"{loc}/options/entry",
        )


def validate_profile_routing(profile: Mapping[str, object], *, loc: str) -> None:
    """``base_url`` is a locator name or http(s) URL; ``api_key`` is a locator."""
    base_url = profile.get("base_url")
    if base_url is not None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile.base_url must be a non-empty string when set",
                location=f"{loc}/base_url",
            )
        if not is_http_url(base_url) and not is_locator_name(base_url):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile.base_url must be ${ENV_NAME} or an http(s) URL",
                location=f"{loc}/base_url",
            )
    api_key = profile.get("api_key")
    if api_key is None:
        return
    if not isinstance(api_key, str) or not _API_KEY_LOCATOR_RE.fullmatch(api_key):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profile.api_key must be an environment variable name (locator only)",
            location=f"{loc}/api_key",
        )
    if api_key.startswith("sk-") or len(api_key) > 64:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profile.api_key looks like a secret value; use the env var name only",
            location=f"{loc}/api_key",
        )
