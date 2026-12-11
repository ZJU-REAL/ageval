"""Role slot binding, CLI profile overrides, and model/stall option guards."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ageval.config.errors import (
    ERROR_INVALID_SCHEMA,
    ERROR_MISSING_BINDING,
    ConfigError,
)
from ageval.config.profile_inspect import model_options
from ageval.config.schema_types import (
    BINDING_FIELD_KEYS,
    OPTIONS_DENYLIST,
    PROFILES_FILENAME,
    ROLE_ID_RE,
    WILDCARD_ROLE,
)

if TYPE_CHECKING:
    from ageval.config.profiles import JobDocument

_BINDING_OVERRIDE_LEAVES = frozenset({"model", "executor", "api_key", "base_url"})
_MODEL_NESTED_LEAVES = frozenset({"id", "api", "timeout", "watchdog"})


def require_upstream_stall_seconds(raw: object, *, location: str) -> int:
    """Reject a bool, a non-integer, or a negative stall budget."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "options.upstream_stall_seconds must be a non-negative integer",
            location=location,
        )
    return raw


def reject_bad_stall_option(profile: Mapping[str, object], *, location: str) -> None:
    """Validate ``upstream_stall_seconds`` on profile and extension options."""
    options = profile.get("options")
    if isinstance(options, Mapping) and "upstream_stall_seconds" in options:
        require_upstream_stall_seconds(
            options["upstream_stall_seconds"],
            location=f"{location}/options/upstream_stall_seconds",
        )
    rows = profile.get("extensions")
    if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
        for index, item in enumerate(rows):
            if not isinstance(item, Mapping):
                continue
            item_options = item.get("options")
            if (
                not isinstance(item_options, Mapping)
                or "upstream_stall_seconds" not in item_options
            ):
                continue
            require_upstream_stall_seconds(
                item_options["upstream_stall_seconds"],
                location=f"{location}/extensions/{index}/options/upstream_stall_seconds",
            )


def assert_nested_model(profile: Mapping[str, object], *, location: str) -> None:
    """Reject a string ``model`` and flat model keys. Omitted model stays omitted."""
    from ageval.model import ModelConfigError, resolve_model

    model = profile.get("model")
    options = model_options(profile)
    try:
        if model is None:
            resolve_model({"id": "omitted"}, options)
        else:
            resolve_model(model, options)
    except ModelConfigError as exc:
        raise ConfigError("model_config", exc.message, location=location) from exc


def assert_slots_have_no_inline_binding(
    slots: Sequence[object],
    *,
    location_prefix: str = "/agent_profiles",
) -> None:
    """Fail closed if a member task.yaml embeds job binding on a role slot."""
    for idx, slot in enumerate(slots):
        if not isinstance(slot, dict):
            continue
        bad = sorted(k for k in BINDING_FIELD_KEYS if k in slot)
        if bad:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "task.yaml agent_profiles declares role slots only "
                f"(job binding fields {bad} belong in dataset {PROFILES_FILENAME})",
                location=f"{location_prefix}/{idx}",
            )


def merge_job_onto_slots(
    slots: Sequence[object],
    job: JobDocument,
    *,
    selected_profile: str | None = None,
    location_prefix: str = "/agent_profiles",
) -> list[dict[str, object]]:
    """Bind every declared role slot; fail closed when a role has no profile."""
    if not slots:
        return []
    merged: list[dict[str, object]] = []
    for idx, slot in enumerate(slots):
        loc = f"{location_prefix}/{idx}"
        if not isinstance(slot, dict):
            raise ConfigError(ERROR_INVALID_SCHEMA, "profile must be a mapping", location=loc)
        pid = slot.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise ConfigError(ERROR_INVALID_SCHEMA, "profile.id required", location=f"{loc}/id")
        role_id = pid.strip()
        profile = job.profile_for(role_id, selected=selected_profile)
        if profile is None:
            wanted = selected_profile or role_id
            raise ConfigError(
                ERROR_MISSING_BINDING,
                f"no agent profile for role {role_id!r} "
                f"(add agent_profiles.{wanted} in dataset {PROFILES_FILENAME} "
                "or pass --profiles / --profile)",
                location=f"{loc}/id",
            )
        row: dict[str, object] = {
            str(k): copy.deepcopy(v) for k, v in slot.items() if k not in BINDING_FIELD_KEYS
        }
        row["id"] = role_id
        for key, val in profile.items():
            if key == "id":
                continue
            row[key] = copy.deepcopy(val)
        merged.append(row)
    return merged


def apply_profile_override(job: JobDocument, pointer: str, value: object) -> None:
    """Apply ``/agent_profiles/<role>/<leaf>`` override onto a job document."""
    prefix = "/agent_profiles/"
    if not pointer.startswith(prefix):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"not a profile override pointer: {pointer}",
            location=pointer,
        )
    rest = pointer[len(prefix) :]
    role_id, _, field = rest.partition("/")
    if not role_id or not field:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profile override must be /agent_profiles/<role_id>/<field>",
            location=pointer,
        )
    if not _is_allowlisted_profile_field(field):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"profile field not allowlisted for override: {field}",
            location=pointer,
        )
    target = job.profiles.get(role_id)
    if target is None:
        # An override on an unnamed role starts from what that role would have
        # got anyway — the wildcard — so one --set does not blank the rest.
        wildcard = job.profiles.get(WILDCARD_ROLE)
        target = copy.deepcopy(dict(wildcard)) if isinstance(wildcard, Mapping) else {}
        job.profiles[role_id] = target
    if field.startswith("options/"):
        options = target.setdefault("options", {})
        if not isinstance(options, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile options must be a mapping",
                location=pointer,
            )
        key = field[len("options/") :]
        if key == "upstream_stall_seconds":
            require_upstream_stall_seconds(value, location=pointer)
        options[key] = value
        return
    if field == "model" or field.startswith("model/"):
        _apply_model_override(target, field, value, location=pointer)
        return
    target[field] = value


def is_profile_override_pointer(pointer: str) -> bool:
    """True when pointer is an allowlisted ``/agent_profiles/<role>/<leaf>`` form."""
    prefix = "/agent_profiles/"
    if not pointer.startswith(prefix):
        return False
    rest = pointer[len(prefix) :]
    role_id, _, field = rest.partition("/")
    if not role_id or not ROLE_ID_RE.fullmatch(role_id):
        return False
    return _is_allowlisted_profile_field(field)


def _is_allowlisted_profile_field(field: str) -> bool:
    if field in _BINDING_OVERRIDE_LEAVES:
        return True
    if field.startswith("model/"):
        rest = field[len("model/") :]
        return rest in _MODEL_NESTED_LEAVES or rest == "reasoning/effort"
    if not field.startswith("options/"):
        return False
    key = field[len("options/") :]
    if not key or "/" in key or not ROLE_ID_RE.fullmatch(key):
        return False
    return key not in OPTIONS_DENYLIST


def _apply_model_override(
    target: dict[str, object],
    field: str,
    value: object,
    *,
    location: str,
) -> None:
    """Write a nested ``model`` mapping, or one allowlisted leaf inside it."""
    if field == "model":
        if not isinstance(value, Mapping):
            raise ConfigError(
                "model_config",
                "model_nested_required",
                location=location,
            )
        target["model"] = copy.deepcopy({str(k): v for k, v in value.items()})
        return
    model = target.get("model")
    if not isinstance(model, dict):
        model = {}
        target["model"] = model
    rest = field[len("model/") :]
    if rest == "id":
        if not isinstance(value, str) or not value.strip():
            raise ConfigError("model_config", f"model_id_invalid:{value!r}", location=location)
        model["id"] = value.strip()
        return
    if rest == "api":
        if not isinstance(value, str) or not value.strip():
            raise ConfigError("model_config", f"model_api_invalid:{value!r}", location=location)
        model["api"] = value.strip()
        return
    if rest == "reasoning/effort":
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(
                "model_config",
                f"reasoning_effort_invalid:{value!r}",
                location=location,
            )
        reasoning = model.get("reasoning")
        if not isinstance(reasoning, dict):
            reasoning = {}
            model["reasoning"] = reasoning
        reasoning["effort"] = value.strip()
        return
    model[rest] = value
