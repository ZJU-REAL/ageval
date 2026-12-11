"""Egress allowlist and ``evaluate_host`` parsing for ``ageval.profiles/1``."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping

from ageval.config.errors import ERROR_INVALID_SCHEMA, ConfigError
from ageval.config.schema_types import EvaluateHostDict, EvaluateHostSpec

EVALUATE_HOST_KEYS = frozenset({"isolated", "environment_options"})
# The scoring box reads the same per-box knobs as the agent box. ``image`` is
# deliberately absent: the recipe stays environment/evaluate.Dockerfile or
# evaluation.docker_image.
EVALUATE_HOST_OPTION_KEYS = frozenset(
    {"network", "egress", "egress_allow", "platform", "user", "python_version"}
)
EGRESS_VALUES = frozenset({"llm"})
# Hostnames only: lowercase, no scheme / path / port. Same exact-match shape
# AllowlistProxy uses after its own normalization.
_EGRESS_HOST_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


def parse_evaluate_host(raw: object, *, location: str) -> EvaluateHostDict:
    """Opt-in second scoring box. Omitted = same-box evaluate."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluate_host must be a mapping",
            location=location,
        )
    unknown = sorted(str(k) for k in raw if k not in EVALUATE_HOST_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown evaluate_host keys: {unknown}",
            location=location,
        )
    isolated = raw.get("isolated")
    options_raw = raw.get("environment_options")
    if isolated is None and options_raw is None:
        return {}
    out: EvaluateHostDict = {}
    if isolated is not None:
        if not isinstance(isolated, bool):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluate_host.isolated must be a boolean",
                location=f"{location}/isolated",
            )
        out["isolated"] = isolated
    if options_raw is not None:
        if not isinstance(options_raw, Mapping):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluate_host.environment_options must be a mapping the box kind understands",
                location=f"{location}/environment_options",
            )
        stored: dict[str, object] = copy.deepcopy({str(k): v for k, v in options_raw.items()})
        unknown_options = sorted(set(stored) - EVALUATE_HOST_OPTION_KEYS)
        if unknown_options:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown evaluate_host.environment_options keys: {unknown_options}",
                location=f"{location}/environment_options",
            )
        validate_egress(
            stored,
            location=f"{location}/environment_options",
            label="evaluate_host.environment_options",
        )
        out["environment_options"] = stored
    return out


def parse_evaluate_host_spec(raw: object, *, location: str) -> EvaluateHostSpec:
    """Parse ``evaluate_host`` into an immutable ``EvaluateHostSpec``."""
    return EvaluateHostSpec.from_mapping(parse_evaluate_host(raw, location=location))


def validate_egress(
    options: dict[str, object],
    *,
    location: str,
    label: str = "environment_options",
) -> None:
    """Validate and canonicalize ``egress`` / ``egress_allow`` in place."""
    if "egress" in options:
        egress = options.get("egress")
        if not isinstance(egress, str) or egress not in EGRESS_VALUES:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"{label}.egress must be llm when set",
                location=f"{location}/egress",
            )
    if "egress_allow" not in options:
        return
    if options.get("egress") not in EGRESS_VALUES:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"{label}.egress_allow requires egress: llm",
            location=f"{location}/egress_allow",
        )
    raw_allow = options.get("egress_allow")
    if not isinstance(raw_allow, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"{label}.egress_allow must be a list of hostnames",
            location=f"{location}/egress_allow",
        )
    hosts: list[str] = []
    for index, item in enumerate(raw_allow):
        hosts.append(_egress_hostname(item, location=f"{location}/egress_allow/{index}"))
    options["egress_allow"] = sorted(set(hosts))


def authored_egress_hosts(options: Mapping[str, object] | None) -> list[str]:
    """Extra hostnames on one box's ``egress_allow`` after lock (empty if omitted)."""
    if not isinstance(options, Mapping):
        return []
    raw = options.get("egress_allow")
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _egress_hostname(raw: object, *, location: str) -> str:
    if not isinstance(raw, str):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "egress_allow entries must be hostnames",
            location=location,
        )
    text = raw.strip().lower().rstrip(".")
    if (
        not text
        or "://" in text
        or "/" in text
        or ":" in text
        or "?" in text
        or "#" in text
        or not _EGRESS_HOST_RE.fullmatch(text)
    ):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "egress_allow entries must be hostnames",
            location=location,
        )
    return text
