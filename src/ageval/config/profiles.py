"""Dataset-root ``profiles.yaml`` — the job document (``ageval.profiles/1``).

The job answers two questions the task must not answer:

* which box wins the ``environment`` exclusive slot;
* which Agent backend, model and credential locator bind each role slot the
  task declared.

A member ``task.yaml`` declares role slots only. ``api_key`` is an environment
variable *name* — never a value.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

import yaml

from ageval.config.errors import (
    ERROR_INVALID_FORMAT,
    ERROR_INVALID_PACKAGE,
    ERROR_INVALID_SCHEMA,
    ConfigError,
)
from ageval.config.profile_egress import (
    authored_egress_hosts,
    parse_evaluate_host,
    parse_evaluate_host_spec,
    validate_egress,
)
from ageval.config.profile_inspect import (
    acp_entry_from_profile,
    display_agent_name,
    display_labels_from_overlay,
    effective_profile,
    environment_from_overlay,
    executor_plugin_options,
    join_display_names,
    model_argument,
    model_id,
    model_options,
    plugin_row_options,
    project_job_overlay,
    reasoning_effort_from_overlay,
    reasoning_effort_from_profile,
    secret_free_options,
)
from ageval.config.profile_overrides import (
    apply_profile_override,
    assert_nested_model,
    assert_slots_have_no_inline_binding,
    is_profile_override_pointer,
    merge_job_onto_slots,
    reject_bad_stall_option,
    require_upstream_stall_seconds,
)
from ageval.config.schema_types import (
    BINDING_FIELD_KEYS,
    DEFAULT_ENVIRONMENT,
    PROFILE_FIELD_KEYS,
    PROFILES_FILENAME,
    PROFILES_FORMAT,
    ROLE_ID_RE,
    WILDCARD_ROLE,
    AgentProfileSpec,
    EvaluateHostDict,
    EvaluateHostSpec,
    JobOverlayDict,
    ProfilesDocumentDict,
    ProfilesSpec,
)

__all__ = [
    "BINDING_FIELD_KEYS",
    "DEFAULT_ENVIRONMENT",
    "PROFILES_FILENAME",
    "PROFILES_FORMAT",
    "PROFILE_FIELD_KEYS",
    "WILDCARD_ROLE",
    "AgentProfileSpec",
    "EvaluateHostDict",
    "EvaluateHostSpec",
    "JobDocument",
    "JobOverlayDict",
    "ProfilesDocumentDict",
    "ProfilesSpec",
    "acp_entry_from_profile",
    "apply_profile_override",
    "assert_nested_model",
    "assert_slots_have_no_inline_binding",
    "authored_egress_hosts",
    "display_agent_name",
    "display_labels_from_overlay",
    "effective_profile",
    "environment_from_overlay",
    "executor_plugin_options",
    "is_profile_override_pointer",
    "job_overlay_to_profiles_document",
    "join_display_names",
    "load_job_document",
    "merge_job_onto_slots",
    "model_argument",
    "model_id",
    "model_options",
    "parse_evaluate_host",
    "parse_evaluate_host_spec",
    "parse_job_mapping",
    "plugin_row_options",
    "project_job_overlay",
    "reasoning_effort_from_overlay",
    "reasoning_effort_from_profile",
    "require_upstream_stall_seconds",
    "resolve_job_document",
    "secret_free_options",
    "write_profiles_yaml",
]


class JobDocument:
    """Parsed ``profiles.yaml``: the environment winner plus role profiles."""

    __slots__ = ("environment", "environment_options", "evaluate_host", "profiles", "source")

    def __init__(
        self,
        *,
        environment: str,
        profiles: Mapping[str, Mapping[str, object]],
        environment_options: Mapping[str, object] | None = None,
        evaluate_host: EvaluateHostDict | Mapping[str, object] | None = None,
        source: str | None = None,
    ) -> None:
        self.environment = environment
        self.environment_options: dict[str, object] = (
            {str(k): v for k, v in environment_options.items()} if environment_options else {}
        )
        eval_host: EvaluateHostDict = {}
        if evaluate_host:
            isolated = evaluate_host.get("isolated")
            if isinstance(isolated, bool):
                eval_host["isolated"] = isolated
            opts = evaluate_host.get("environment_options")
            if isinstance(opts, Mapping):
                eval_host["environment_options"] = {str(k): v for k, v in opts.items()}
        self.evaluate_host: EvaluateHostDict = eval_host
        self.profiles: dict[str, dict[str, object]] = {
            str(role): (dict(row) if not isinstance(row, dict) else row)
            for role, row in profiles.items()
        }
        self.source = source

    def profile_for(
        self,
        role_id: str,
        *,
        selected: str | None = None,
    ) -> dict[str, object] | None:
        """Resolve one role: ``--profile`` selection, exact row, then wildcard."""
        if selected is not None:
            row = self.profiles.get(selected)
            return copy.deepcopy(row) if isinstance(row, Mapping) else None
        for key in (role_id, WILDCARD_ROLE):
            row = self.profiles.get(key)
            if isinstance(row, Mapping):
                return copy.deepcopy(row)
        return None

    def to_spec(self) -> ProfilesSpec:
        """Return an immutable ``ProfilesSpec`` snapshot of this document."""
        frozen_profiles = MappingProxyType(
            {
                role_id: AgentProfileSpec.from_mapping(role_id, row)
                for role_id, row in self.profiles.items()
            }
        )
        return ProfilesSpec(
            environment=self.environment,
            profiles=frozen_profiles,
            environment_options=MappingProxyType(copy.deepcopy(self.environment_options)),
            evaluate_host=EvaluateHostSpec.from_mapping(self.evaluate_host),
            source=self.source,
        )


def load_job_document(path: Path) -> JobDocument:
    """Load and validate one ``ageval.profiles/1`` document."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            ERROR_INVALID_PACKAGE,
            f"cannot read profiles file: {exc}",
            location=str(path),
        ) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"invalid YAML: {exc}",
            location=str(path),
        ) from exc
    if data is None:
        raise ConfigError(ERROR_INVALID_SCHEMA, "empty profiles document", location=str(path))
    if not isinstance(data, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profiles document root must be a mapping",
            location=str(path),
        )
    return parse_job_mapping(data, location=str(path))


def resolve_job_document(
    dataset_root: Path,
    *,
    profiles_path: Path | str | None = None,
) -> JobDocument:
    """Job document for this run: ``--profiles`` file, else the dataset root file."""
    if profiles_path is not None:
        path = Path(profiles_path).expanduser().resolve(strict=False)
        if not path.is_file():
            raise ConfigError(
                ERROR_INVALID_PACKAGE,
                f"profiles file not found: {profiles_path}",
                location=str(profiles_path),
            )
        return load_job_document(path)
    root = Path(dataset_root).expanduser().resolve(strict=False)
    path = root / PROFILES_FILENAME
    if not path.is_file():
        return JobDocument(environment=DEFAULT_ENVIRONMENT, profiles={}, source=None)
    return load_job_document(path)


def parse_job_mapping(
    raw: Mapping[str, object],
    *,
    location: str = "profiles.yaml",
) -> JobDocument:
    """Validate a job document and return it."""
    fmt = raw.get("format")
    if fmt is not None:
        if not isinstance(fmt, str) or not fmt:
            raise ConfigError(
                ERROR_INVALID_FORMAT,
                "missing or invalid format",
                location=f"{location}:/format",
            )
        if fmt != PROFILES_FORMAT:
            raise ConfigError(
                ERROR_INVALID_FORMAT,
                f"unsupported profiles format: {fmt}",
                location=f"{location}:/format",
            )

    unknown_top = set(raw) - {
        "format",
        "environment",
        "environment_options",
        "evaluate_host",
        "agent_profiles",
    }
    if unknown_top:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown profiles keys: {sorted(unknown_top)}",
            location=f"{location}:/",
        )

    env_raw = raw.get("environment", DEFAULT_ENVIRONMENT)
    if not isinstance(env_raw, str) or not env_raw.strip():
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "environment must be the id of the box kind that wins the slot",
            location=f"{location}:/environment",
        )

    env_options_raw = raw.get("environment_options") or {}
    if not isinstance(env_options_raw, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "environment_options must be a mapping the box kind understands",
            location=f"{location}:/environment_options",
        )
    env_options: dict[str, object] = copy.deepcopy({str(k): v for k, v in env_options_raw.items()})
    validate_egress(
        env_options,
        location=f"{location}:/environment_options",
        label="environment_options",
    )

    evaluate_host_raw = parse_evaluate_host(
        raw.get("evaluate_host"),
        location=f"{location}:/evaluate_host",
    )

    profiles_raw = raw.get("agent_profiles")
    if profiles_raw is None:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "profiles document requires agent_profiles mapping",
            location=f"{location}:/agent_profiles",
        )
    if not isinstance(profiles_raw, dict):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "agent_profiles must be a mapping of role id → profile",
            location=f"{location}:/agent_profiles",
        )

    out: dict[str, dict[str, object]] = {}
    for role_id, profile in profiles_raw.items():
        if not isinstance(role_id, str) or not role_id.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "profile role id must be a non-empty string",
                location=f"{location}:/agent_profiles",
            )
        rid = role_id.strip()
        if rid != WILDCARD_ROLE and not ROLE_ID_RE.fullmatch(rid):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"invalid profile role id: {rid!r}",
                location=f"{location}:/agent_profiles/{rid}",
            )
        if not isinstance(profile, dict):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "each profile must be a mapping",
                location=f"{location}:/agent_profiles/{rid}",
            )
        unknown = set(profile) - PROFILE_FIELD_KEYS
        if unknown:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"unknown profile keys for {rid!r}: {sorted(unknown)}",
                location=f"{location}:/agent_profiles/{rid}",
            )
        row: dict[str, object] = copy.deepcopy({str(k): v for k, v in profile.items()})
        out[rid] = row
        loc = f"{location}:/agent_profiles/{rid}"
        reject_bad_stall_option(row, location=loc)
        assert_nested_model(row, location=loc)
    return JobDocument(
        environment=env_raw.strip(),
        environment_options=env_options,
        evaluate_host=copy.deepcopy(evaluate_host_raw),
        profiles=out,
        source=location,
    )


def job_overlay_to_profiles_document(overlay: Mapping[str, object]) -> ProfilesDocumentDict:
    """Turn a secret-free job overlay back into an ``ageval.profiles/1`` document."""
    profiles_raw = overlay.get("agent_profiles")
    if not isinstance(profiles_raw, Mapping):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "job_overlay.agent_profiles must be a mapping",
            location="/job_overlay/agent_profiles",
        )
    profiles: dict[str, object] = {}
    for role_id, raw in profiles_raw.items():
        if not isinstance(raw, Mapping):
            profiles[str(role_id)] = raw
            continue
        row: dict[str, object] = {str(k): v for k, v in raw.items()}
        api_key = row.get("api_key")
        if isinstance(api_key, str) and api_key and not api_key.startswith("${"):
            row["api_key"] = f"${{{api_key}}}"
        base_url = row.get("base_url")
        if (
            isinstance(base_url, str)
            and base_url
            and not base_url.startswith("${")
            and not base_url.startswith(("http://", "https://"))
        ):
            row["base_url"] = f"${{{base_url}}}"
        profiles[str(role_id)] = row
    document: ProfilesDocumentDict = {
        "format": PROFILES_FORMAT,
        "environment": str(overlay.get("environment") or DEFAULT_ENVIRONMENT),
        "agent_profiles": profiles,
    }
    options = overlay.get("environment_options")
    if isinstance(options, Mapping) and options:
        document["environment_options"] = {str(k): v for k, v in options.items()}
    evaluate_host = overlay.get("evaluate_host")
    if isinstance(evaluate_host, Mapping) and evaluate_host:
        document["evaluate_host"] = parse_evaluate_host(
            evaluate_host,
            location="job_overlay:/evaluate_host",
        )
    parse_job_mapping(document, location="job_overlay")
    return document


def write_profiles_yaml(path: Path, document: Mapping[str, object]) -> None:
    """Write a job document as YAML (UTF-8)."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(dict(document), sort_keys=False, allow_unicode=True)
    path.write_text(text, encoding="utf-8")
