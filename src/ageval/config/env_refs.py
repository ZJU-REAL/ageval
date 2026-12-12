"""Profile binding ``${ENV_NAME}`` refs.

``api_key: ${NAME}`` unwraps to locator ``NAME`` (value never enters the lock).
``base_url`` accepts ``${NAME}`` (lock stores the name; spawn reads env) or a
literal ``http(s)`` URL (lock stores the URL). Bare locator names are rejected.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from ageval.config.errors import ERROR_INVALID_SCHEMA, ERROR_MISSING_REFERENCE, ConfigError

_ENV_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_EMBEDDED_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_LOCATOR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


PREPARE_TRUST_ENV = "AGEVAL_PREPARE_TRUST"
KEEP_RECOVERY_STATE_ENV = "AGEVAL_KEEP_RECOVERY_STATE"
KEEP_BOX_ENV = "AGEVAL_KEEP_BOX"
ACP_PROBE_CONCURRENCY_ENV = "AGEVAL_ACP_PROBE_CONCURRENCY"


def acp_probe_concurrency_raw(env: Mapping[str, str] | None = None) -> str:
    """Raw ``AGEVAL_ACP_PROBE_CONCURRENCY`` value. Empty means unset."""
    if env is not None:
        return env.get(ACP_PROBE_CONCURRENCY_ENV, "")
    return expand_embedded_env(
        "${AGEVAL_ACP_PROBE_CONCURRENCY:-}",
        location=ACP_PROBE_CONCURRENCY_ENV,
    )


def keep_recovery_state_raw(env: Mapping[str, str] | None = None) -> str:
    """Raw ``AGEVAL_KEEP_RECOVERY_STATE`` value. Empty means unset."""
    if env is not None:
        return env.get(KEEP_RECOVERY_STATE_ENV, "")
    return expand_embedded_env(
        "${AGEVAL_KEEP_RECOVERY_STATE:-}",
        location=KEEP_RECOVERY_STATE_ENV,
    )


def keep_box_raw(env: Mapping[str, str] | None = None) -> str:
    """Raw ``AGEVAL_KEEP_BOX`` value. Empty means unset (delete the box)."""
    if env is not None:
        return env.get(KEEP_BOX_ENV, "")
    return expand_embedded_env(
        "${AGEVAL_KEEP_BOX:-}",
        location=KEEP_BOX_ENV,
    )


def prepare_trust_entries() -> frozenset[str]:
    """Trust list for dataset prepare scripts (dataset_ids or root paths)."""
    import os

    raw = os.environ.get(PREPARE_TRUST_ENV) or ""
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def prepare_script_env(dataset_root: str) -> dict[str, str]:
    """Child environment for a dataset prepare script."""
    import os

    env = dict(os.environ)
    env["AGEVAL_DATASET_ROOT"] = dataset_root
    return env


def expand_embedded_env(value: str, *, location: str) -> str:
    """Resolve ``${VAR}`` and ``${VAR:-default}`` from the host process.

    An empty or unset name without a default fails. The authored template stays
    in the lock; callers expand only in memory when a box starts.
    """
    import os

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        found = os.environ.get(name)
        if found is not None and found != "":
            return found
        if match.group(2) is not None:
            return match.group(2)
        raise ConfigError(
            ERROR_MISSING_REFERENCE,
            f"environment variable {name} is unset",
            location=location,
        )

    return _EMBEDDED_ENV.sub(replace, value)


def parse_env_ref(raw: str) -> str | None:
    text = raw.strip()
    match = _ENV_REF.fullmatch(text)
    return match.group(1) if match else None


def extract_env_refs(value: str, *, location: str) -> tuple[str, ...]:
    """Validate and return all ``${ENV_NAME}`` locator names embedded in *value*.

    Rejects malformed ``${...}`` markers and ``${VAR:-default}`` fallbacks so
    default secret literals cannot be embedded in task configs.
    """
    if "${" not in value:
        return ()
    names: list[str] = []
    cursor = 0
    for match in _EMBEDDED_ENV.finditer(value):
        if "${" in value[cursor : match.start()]:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "invalid ${ENV_NAME} locator syntax",
                location=location,
            )
        if match.group(2) is not None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "default values inside ${ENV_NAME} locators are not allowed",
                location=location,
            )
        names.append(match.group(1))
        cursor = match.end()
    if "${" in value[cursor:]:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "unclosed or invalid ${ENV_NAME} locator syntax",
            location=location,
        )
    return tuple(names)


def expand_env_template(
    value: str,
    *,
    environ: Mapping[str, str] | None = None,
    location: str,
) -> tuple[str, tuple[str, ...]]:
    """Expand ``${ENV_NAME}`` locators in memory; return ``(expanded, resolved_values)``."""
    refs = extract_env_refs(value, location=location)
    if not refs:
        return value, ()
    resolved_values: list[str] = []

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if environ is not None:
            found = environ.get(name)
            if found is None or found == "":
                raise ConfigError(
                    ERROR_MISSING_REFERENCE,
                    f"environment variable {name} is unset",
                    location=location,
                )
            resolved_values.append(found)
            return found
        found = expand_embedded_env(f"${{{name}}}", location=location)
        resolved_values.append(found)
        return found

    return _EMBEDDED_ENV.sub(replace, value), tuple(resolved_values)


def expand_api_key_locator(raw: str, *, location: str) -> str:
    name = parse_env_ref(raw)
    if name is None:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profile.api_key must be ${ENV_NAME} (env locator; never a bare name or secret)",
            location=location,
        )
    return name


def is_http_url(raw: str) -> bool:
    text = raw.strip()
    return text.startswith(("http://", "https://"))


def is_locator_name(raw: str) -> bool:
    text = raw.strip()
    return bool(_LOCATOR_NAME_RE.fullmatch(text)) and 0 < len(text) <= 64


def expand_base_url_locator(raw: str, *, location: str) -> str:
    """Unwrap ``${NAME}`` to ``NAME``; keep an ``http(s)`` URL as a literal."""
    from ageval.config.locator import locked_base_url, parse_base_url

    return locked_base_url(parse_base_url(raw, location=location))


def resolve_locked_base_url(
    raw: str | None,
    *,
    environ: Mapping[str, str] | None = None,
    location: str = "/agent_profiles/base_url",
) -> str | None:
    """Turn a locked ``base_url`` (locator name or URL) into a URL at spawn."""
    from ageval.config.locator import EnvLocator, HttpUrl, parse_locked_base_url, resolve

    loc = parse_locked_base_url(raw)
    if loc is None:
        if raw is None or not str(raw).strip():
            return None
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "locked base_url must be an env locator name or an http(s) URL",
            location=location,
        )
    if isinstance(loc, HttpUrl):
        return loc.value
    assert isinstance(loc, EnvLocator)
    return resolve(loc, environ=environ, location=location)


def expand_profile_env_refs(
    profile: dict[str, object],
    *,
    location: str,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Rewrite api_key / base_url ${} refs in place on one profile."""
    del environ
    api_key = profile.get("api_key")
    if api_key is not None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile.api_key must be a non-empty ${ENV_NAME} when set",
                location=f"{location}/api_key",
            )
        profile["api_key"] = expand_api_key_locator(api_key, location=f"{location}/api_key")
    base_url = profile.get("base_url")
    if base_url is not None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile.base_url must be a non-empty string when set",
                location=f"{location}/base_url",
            )
        profile["base_url"] = expand_base_url_locator(
            base_url,
            location=f"{location}/base_url",
        )
