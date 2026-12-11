"""Profile inspection, display labels, and secret-free job overlay projection."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence

from ageval.config.model import thaw
from ageval.config.schema_types import (
    OPTIONS_DENYLIST,
    WILDCARD_ROLE,
    EvaluateHostDict,
    JobOverlayDict,
)


def secret_free_options(options: Mapping[str, object] | None) -> dict[str, object]:
    """Opaque plugin options minus denylisted / private keys."""
    if not isinstance(options, Mapping):
        return {}
    return {
        str(k): v
        for k, v in options.items()
        if str(k) not in OPTIONS_DENYLIST and not str(k).startswith("_")
    }


def _secret_free_extension_row(item: Mapping[str, object]) -> dict[str, object]:
    out: dict[str, object] = {str(k): copy.deepcopy(v) for k, v in item.items() if k != "options"}
    raw_opts = item.get("options")
    cleaned = secret_free_options(raw_opts if isinstance(raw_opts, Mapping) else None)
    if cleaned:
        out["options"] = cleaned
    return out


def model_options(profile: Mapping[str, object]) -> dict[str, object]:
    """Profile options plus extension options, so flat model keys cannot hide."""
    opts: dict[str, object] = {}
    raw = profile.get("options")
    if isinstance(raw, Mapping):
        opts.update({str(k): v for k, v in raw.items()})
    rows = profile.get("extensions")
    if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
        for item in rows:
            if not isinstance(item, Mapping):
                continue
            item_options = item.get("options")
            if not isinstance(item_options, Mapping):
                continue
            for key, value in item_options.items():
                opts.setdefault(str(key), value)
    return opts


def plugin_row_options(profile: Mapping[str, object], plugin_id: str) -> dict[str, object]:
    """Options for *plugin_id*: profile ``options`` then its extensions row."""
    found: dict[str, object] = {}
    if str(profile.get("executor") or "").strip() == plugin_id:
        raw = profile.get("options")
        if isinstance(raw, Mapping):
            found.update({str(k): v for k, v in raw.items()})
    rows = profile.get("extensions")
    if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
        for item in rows:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("plugin") or "").strip() != plugin_id:
                continue
            raw = item.get("options")
            if isinstance(raw, Mapping):
                found.update({str(k): v for k, v in raw.items()})
    return found


def executor_plugin_options(profile: Mapping[str, object]) -> dict[str, object]:
    """Options for the plugin that wins ``executor`` in this profile."""
    executor = str(profile.get("executor") or "").strip()
    return plugin_row_options(profile, executor) if executor else {}


def effective_profile(
    profiles: Mapping[str, Mapping[str, object]],
    role_id: str,
) -> dict[str, object] | None:
    """Resolve one role: exact row, else the wildcard row. ``None`` when neither."""
    for key in (role_id, WILDCARD_ROLE):
        row = profiles.get(key)
        if isinstance(row, Mapping):
            return copy.deepcopy({str(k): v for k, v in row.items()})
    return None


def acp_entry_from_profile(profile: Mapping[str, object]) -> str | None:
    """Which ACP entry this profile names.

    The profile's own ``options`` is where a job says it; the ``- plugin: acp``
    row is the older spelling and still reads the same.
    """
    for source in (profile.get("options"), plugin_row_options(profile, "acp")):
        if not isinstance(source, Mapping):
            continue
        entry = source.get("entry")
        if entry is not None and str(entry).strip():
            return str(entry).strip()
    return None


def display_agent_name(profile: Mapping[str, object]) -> str:
    """Jobs / Hub agent axis: ``label`` → the entry → ``executor``.

    Reads a projected actor row (which carries ``entry`` directly) as readily as
    a full profile, because both describe the same actor.
    """
    label = profile.get("label")
    if isinstance(label, str) and label.strip():
        return label.strip()
    projected = profile.get("entry")
    if isinstance(projected, str) and projected.strip():
        return projected.strip()
    executor = str(profile.get("executor") or "").strip()
    if executor == "acp":
        return acp_entry_from_profile(profile) or executor
    return executor


def join_display_names(names: Sequence[str]) -> str:
    """Collapse identical names; join distinct ones with ``+``."""
    cleaned = [n.strip() for n in names if isinstance(n, str) and n.strip()]
    if not cleaned:
        return ""
    if len(set(cleaned)) == 1:
        return cleaned[0]
    return "+".join(cleaned)


def model_argument(raw: object) -> str | dict[str, object] | None:
    """Profile ``model`` as a factory receives it: a string id or a nested mapping.

    Locked configs freeze nested mappings to ``MappingProxyType``. ``deepcopy`` of
    a shallow ``dict(raw)`` leaves nested proxies unpickleable; ``thaw`` returns
    plain dict/list all the way down.
    """
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    if isinstance(raw, Mapping):
        thawed = thaw(raw)
        return thawed if isinstance(thawed, dict) else dict(thawed)
    return None


def model_id(raw: object) -> str:
    """Display / evidence id. Nested ``model.id``, otherwise the string id."""
    parsed = model_argument(raw)
    if isinstance(parsed, str):
        return parsed
    if isinstance(parsed, dict):
        ident = parsed.get("id")
        if isinstance(ident, str) and ident.strip():
            return ident.strip()
    return ""


def _nested_reasoning_effort(model: object) -> str:
    if not isinstance(model, Mapping):
        return ""
    reasoning = model.get("reasoning")
    if not isinstance(reasoning, Mapping):
        return ""
    effort = reasoning.get("effort")
    if isinstance(effort, str) and effort.strip():
        return effort.strip()
    return ""


def reasoning_effort_from_profile(profile: Mapping[str, object] | None) -> str:
    """Nested ``model.reasoning.effort``, else flat ``options.reasoning_effort``."""
    if not isinstance(profile, Mapping):
        return ""
    nested = _nested_reasoning_effort(profile.get("model"))
    if nested:
        return nested
    executor = str(profile.get("executor") or "").strip()
    sources: list[object] = [profile.get("options")]
    if executor:
        sources.append(plugin_row_options(profile, executor))
    sources.append(plugin_row_options(profile, "acp"))
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        raw = source.get("reasoning_effort")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _overlay_profiles(overlay: Mapping[str, object] | None) -> Mapping[str, object]:
    if not isinstance(overlay, Mapping):
        return {}
    profiles = overlay.get("agent_profiles")
    return profiles if isinstance(profiles, Mapping) else {}


def display_labels_from_overlay(overlay: Mapping[str, object] | None) -> tuple[str, str]:
    """``(agent_label, model_label)`` from a secret-free ``job_overlay``."""
    profiles = _overlay_profiles(overlay)
    if not profiles:
        return "", ""
    agents: list[str] = []
    models: list[str] = []
    for raw in profiles.values():
        if not isinstance(raw, Mapping):
            continue
        agents.append(display_agent_name(raw))
        models.append(model_id(raw.get("model")))
    return join_display_names(agents), join_display_names(models)


def reasoning_effort_from_overlay(overlay: Mapping[str, object] | None) -> str:
    """Join distinct reasoning efforts across a ``job_overlay``."""
    found = [
        reasoning_effort_from_profile(raw)
        for raw in _overlay_profiles(overlay).values()
        if isinstance(raw, Mapping)
    ]
    return join_display_names([effort for effort in found if effort])


def environment_from_overlay(overlay: Mapping[str, object] | None) -> str:
    """Box kind recorded in a ``job_overlay``."""
    if not isinstance(overlay, Mapping):
        return ""
    kind = overlay.get("environment")
    return kind.strip() if isinstance(kind, str) else ""


def _copy_evaluate_host(raw: Mapping[str, object]) -> EvaluateHostDict:
    copied: EvaluateHostDict = {}
    isolated = raw.get("isolated")
    if isinstance(isolated, bool):
        copied["isolated"] = isolated
    opts = raw.get("environment_options")
    if isinstance(opts, Mapping):
        copied["environment_options"] = copy.deepcopy({str(k): v for k, v in opts.items()})
    return copied


def project_job_overlay(
    profiles: Mapping[str, Mapping[str, object]],
    *,
    environment: str,
    environment_options: Mapping[str, object] | None = None,
    evaluate_host: Mapping[str, object] | None = None,
    role_ids: Sequence[str] | None = None,
) -> JobOverlayDict:
    """Secret-free projection of the job used for this lock.

    Includes only locator *names* for ``api_key``, never values.
    """
    keys = list(role_ids) if role_ids is not None else sorted(profiles)
    out: dict[str, dict[str, object]] = {}
    for rid in keys:
        raw = profiles.get(rid)
        if not isinstance(raw, Mapping):
            # A role the job did not name takes the wildcard profile whole.
            raw = profiles.get(WILDCARD_ROLE)
        if not isinstance(raw, Mapping):
            continue
        row: dict[str, object] = {}
        for key in ("executor", "model", "base_url", "api_key", "label", "agent_ref", "overlays"):
            if raw.get(key) is not None:
                row[key] = copy.deepcopy(raw[key])
        raw_opts = raw.get("options")
        options = secret_free_options(raw_opts if isinstance(raw_opts, Mapping) else None)
        if options:
            row["options"] = options
        extensions = raw.get("extensions")
        if isinstance(extensions, Sequence) and not isinstance(extensions, (str, bytes)):
            row["extensions"] = [
                _secret_free_extension_row(item)
                if isinstance(item, Mapping)
                else copy.deepcopy(item)
                for item in extensions
            ]
        if row:
            out[rid] = row
    overlay: JobOverlayDict = {"environment": environment, "agent_profiles": out}
    if environment_options:
        # Locator names only: an option like ``${FLEET_HOST}`` stays unresolved.
        overlay["environment_options"] = secret_free_options(environment_options)
    if evaluate_host:
        copied_host = _copy_evaluate_host(evaluate_host)
        if copied_host:
            overlay["evaluate_host"] = copied_host
    return overlay
