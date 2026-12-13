"""Strongly typed config schemas: immutable specs and wire-shape TypedDicts.

Leaf module inside ``ageval.config`` (stdlib only). Shared across profile
parsing, document validation, provenance, runtime identity, and lock models so
config boundaries expose typed specs and TypedDicts instead of untyped dicts.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NotRequired, TypedDict

# --- shared profile constants ------------------------------------------------

PROFILES_FILENAME = "profiles.yaml"
PROFILES_FORMAT = "ageval.profiles/1"
DEFAULT_ENVIRONMENT = "docker"

# Keys allowed on one agent profile. ``agent_ref`` is provenance injected by the
# ``--agent`` projection — it names where a profile came from, never identity.
PROFILE_FIELD_KEYS = frozenset(
    {
        "executor",
        "model",
        "options",
        "api_key",
        "base_url",
        "extensions",
        "label",
        "agent_ref",
        "overlays",
    }
)

# Job binding fields a member task.yaml may never declare on a role slot.
BINDING_FIELD_KEYS = PROFILE_FIELD_KEYS

# Default profile for any role the job did not name explicitly.
WILDCARD_ROLE = "*"

# Plugin options are opaque, except these: they are entry-registry truth and
# never ride the job axis.
OPTIONS_DENYLIST = frozenset(
    {
        "command",
        "args",
        "detect_command",
        "install_command",
        "version",
        "acp_command",
        "engine_command",
        "acp_version",
        "credential_env_names",
    }
)

ROLE_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")

_EMPTY_MAPPING: Mapping[str, object] = MappingProxyType({})


def _freeze_mapping(raw: Mapping[str, object] | None) -> Mapping[str, object]:
    if not raw:
        return _EMPTY_MAPPING
    return MappingProxyType({str(k): _freeze_value(v) for k, v in raw.items()})


def _freeze_value(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze_value(item) for item in value)
    return value


# --- wire / lock TypedDicts --------------------------------------------------


class EvaluateHostDict(TypedDict, total=False):
    """Normalized ``evaluate_host`` section of a job document."""

    isolated: bool
    environment_options: dict[str, object]


class JobOverlayDict(TypedDict):
    """Secret-free job projection stored inside lock and suite evidence."""

    environment: str
    agent_profiles: dict[str, dict[str, object]]
    environment_options: NotRequired[dict[str, object]]
    evaluate_host: NotRequired[EvaluateHostDict]


class ProfilesDocumentDict(TypedDict):
    """Serializable ``ageval.profiles/1`` YAML document."""

    format: str
    environment: str
    agent_profiles: dict[str, object]
    environment_options: NotRequired[dict[str, object]]
    evaluate_host: NotRequired[EvaluateHostDict]


class ProvenanceUpstream(TypedDict, total=False):
    """Upstream source coordinates for replicated packages/tasks."""

    name: str
    url: str
    ref: str
    commit: str
    task_id: str
    paper: str


class ProvenanceParity(TypedDict, total=False):
    """Self-declared parity claims and known gaps."""

    claims: list[str]
    known_gaps: list[str]


class ProvenanceDict(TypedDict):
    """Validated provenance mapping (dataset- or task-level)."""

    kind: str
    upstream: NotRequired[ProvenanceUpstream]
    parity: NotRequired[ProvenanceParity]


class CollectRow(TypedDict, total=False):
    """One normalized ``evaluation.collect`` lock row."""

    path: str
    service: str
    command: str
    timeout_sec: int | float
    exclude: list[str]


class ResolvedArtifactRef(TypedDict):
    """One publishable artifact row in ``resolved_references``."""

    id: str
    path: str
    kind: NotRequired[str]
    exclude: NotRequired[list[str]]


class ResolvedEvalInputRef(TypedDict, total=False):
    """One evaluation input row in ``resolved_references``."""

    artifact: str
    package_path: str
    target: str


class EvalEnvironmentRef(TypedDict, total=False):
    """One named scoring environment recipe in ``resolved_references``."""

    dockerfile: str
    docker_image: str
    context: str


class ResolvedReferencesDict(TypedDict):
    """Resolved file-based defaults collected from a task package."""

    run_entrypoint: str
    run_module_file: str
    evaluation_entrypoint: str
    evaluation_module_file: str
    artifacts: list[ResolvedArtifactRef]
    evaluation_inputs: list[ResolvedEvalInputRef]
    environment_dockerfile: NotRequired[str]
    environment_evaluate_dockerfile: NotRequired[str]
    environment_compose: NotRequired[str]
    environment_setup: NotRequired[str]
    seed_dir: NotRequired[str]
    evaluation_dir: NotRequired[str]
    evaluation_docker_image: NotRequired[str]
    evaluation_environments: NotRequired[dict[str, EvalEnvironmentRef]]
    evaluation_collect: NotRequired[list[CollectRow]]


class AgentIdentityDict(TypedDict):
    """Canonical plaza object for an agent runtime fingerprint."""

    agent: str


class McpServerDict(TypedDict):
    """Canonical locked ``mcp_servers[*]`` row (secret-free)."""

    name: str
    transport: str
    resettable: bool
    command: NotRequired[str]
    args: NotRequired[list[str]]
    url: NotRequired[str]
    env: NotRequired[dict[str, str]]
    headers: NotRequired[dict[str, str]]
    version: NotRequired[str]
    digest: NotRequired[str]
    image: NotRequired[str]
    direct: NotRequired[bool]


class CanonicalLockPayload(TypedDict):
    """Canonical digest payload for ``LockedTaskConfig`` (everything except ``digest``)."""

    format: str
    dataset_id: str
    dataset_version: str
    task_id: str
    environment: str
    profile: str | None
    agent_profiles: object
    parameters: object
    requires: object
    limits: object
    artifacts: object
    evaluation: object
    resolution: list[dict[str, str]]
    resolved_references: object
    mcp_servers: NotRequired[object]
    provenance: NotRequired[object]
    job_overlay: NotRequired[object]
    extension_bindings: NotRequired[object]
    acp_user_entries: NotRequired[object]


# --- immutable parsed specs --------------------------------------------------


@dataclass(frozen=True, slots=True)
class DatasetDefaults:
    """Optional dataset-level defaults consumed only by suite scheduling."""

    max_concurrent_tasks: int | None = None


@dataclass(frozen=True, slots=True)
class DatasetAsset:
    """One declarative downloadable asset (path + url + pinned sha256)."""

    path: str
    url: str
    sha256: str


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Immutable dataset root document (``ageval.dataset/1``)."""

    format: str
    dataset_id: str
    version: str
    tasks_root: str
    description: str | None = None
    defaults: DatasetDefaults | None = None
    # Optional dataset-wide provenance; member task.yaml may fully override.
    provenance: ProvenanceDict | None = None
    assets: tuple[DatasetAsset, ...] = ()
    prepare: str | None = None


@dataclass(frozen=True, slots=True)
class EvaluateHostSpec:
    """Immutable parsed ``evaluate_host`` section."""

    isolated: bool = False
    environment_options: Mapping[str, object] = field(default_factory=lambda: _EMPTY_MAPPING)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object] | None) -> EvaluateHostSpec:
        if not raw:
            return cls()
        isolated = bool(raw.get("isolated", False))
        opts = raw.get("environment_options")
        frozen_opts = _freeze_mapping(opts) if isinstance(opts, Mapping) else _EMPTY_MAPPING
        return cls(isolated=isolated, environment_options=frozen_opts)

    def to_dict(self) -> EvaluateHostDict:
        out: EvaluateHostDict = {}
        if self.isolated:
            out["isolated"] = True
        if self.environment_options:
            out["environment_options"] = {str(k): v for k, v in self.environment_options.items()}
        return out


@dataclass(frozen=True, slots=True)
class AgentProfileSpec:
    """Immutable view of one parsed role binding from ``profiles.yaml``."""

    role_id: str
    executor: str | None = None
    model: str | Mapping[str, object] | None = None
    options: Mapping[str, object] = field(default_factory=lambda: _EMPTY_MAPPING)
    api_key: str | None = None
    base_url: str | None = None
    extensions: tuple[Mapping[str, object], ...] = ()
    label: str | None = None
    agent_ref: str | None = None
    overlays: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, role_id: str, raw: Mapping[str, object]) -> AgentProfileSpec:
        raw_executor = raw.get("executor")
        executor = (
            raw_executor.strip() if isinstance(raw_executor, str) and raw_executor.strip() else None
        )

        raw_model = raw.get("model")
        model: str | Mapping[str, object] | None
        if isinstance(raw_model, str):
            model = raw_model.strip() or None
        elif isinstance(raw_model, Mapping):
            model = _freeze_mapping(raw_model)
        else:
            model = None

        raw_options = raw.get("options")
        options = (
            _freeze_mapping(raw_options) if isinstance(raw_options, Mapping) else _EMPTY_MAPPING
        )

        raw_api_key = raw.get("api_key")
        api_key = raw_api_key if isinstance(raw_api_key, str) else None

        raw_base_url = raw.get("base_url")
        base_url = raw_base_url if isinstance(raw_base_url, str) else None

        raw_exts = raw.get("extensions")
        extensions: tuple[Mapping[str, object], ...] = ()
        if isinstance(raw_exts, list | tuple):
            extensions = tuple(
                _freeze_mapping(item) for item in raw_exts if isinstance(item, Mapping)
            )

        raw_label = raw.get("label")
        label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else None

        raw_ref = raw.get("agent_ref")
        agent_ref = raw_ref.strip() if isinstance(raw_ref, str) and raw_ref.strip() else None

        raw_overlays = raw.get("overlays")
        overlays: tuple[str, ...] = ()
        if isinstance(raw_overlays, list | tuple):
            overlays = tuple(str(p) for p in raw_overlays if isinstance(p, str))

        return cls(
            role_id=role_id,
            executor=executor,
            model=model,
            options=options,
            api_key=api_key,
            base_url=base_url,
            extensions=extensions,
            label=label,
            agent_ref=agent_ref,
            overlays=overlays,
        )


@dataclass(frozen=True, slots=True)
class ProfilesSpec:
    """Immutable snapshot of a parsed ``ageval.profiles/1`` document."""

    environment: str
    profiles: Mapping[str, AgentProfileSpec]
    environment_options: Mapping[str, object] = field(default_factory=lambda: _EMPTY_MAPPING)
    evaluate_host: EvaluateHostSpec = field(default_factory=EvaluateHostSpec)
    source: str | None = None

    def profile_for(self, role_id: str, *, selected: str | None = None) -> AgentProfileSpec | None:
        if selected is not None:
            return self.profiles.get(selected)
        return self.profiles.get(role_id) or self.profiles.get(WILDCARD_ROLE)


@dataclass(frozen=True, slots=True)
class TaskLimitsSpec:
    """Immutable validated ``limits`` block from ``ageval.task/1``."""

    wall_time_seconds: int | None = None
    environment_seconds: int | None = None
    evaluate_seconds: int | None = None
    agent_invocations: int | None = None
    agent_concurrency: int | None = None


@dataclass(frozen=True, slots=True)
class PublishableArtifactSpec:
    """Immutable validated ``artifacts.publishable[*]`` entry."""

    id: str
    path: str
    kind: str = "file"
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EvaluationEnvironmentSpec:
    """Immutable validated ``evaluation.environments.<name>`` recipe."""

    dockerfile: str | None = None
    docker_image: str | None = None
    context: str | None = None


@dataclass(frozen=True, slots=True)
class EvaluationSpec:
    """Immutable validated ``evaluation`` block from ``ageval.task/1``."""

    entrypoint: str | None = None
    docker_image: str | None = None
    inputs: tuple[Mapping[str, object], ...] = ()
    environments: Mapping[str, EvaluationEnvironmentSpec] = field(
        default_factory=lambda: MappingProxyType({})
    )
    collect: tuple[CollectRow, ...] = ()


@dataclass(frozen=True, slots=True)
class McpServerSpec:
    """Immutable validated ``mcp_servers[*]`` declaration from ``ageval.task/1``."""

    name: str
    transport: str
    resettable: bool = True
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    headers: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    version: str | None = None
    digest: str | None = None
    image: str | None = None
    direct: bool = False


@dataclass(frozen=True, slots=True)
class TaskSpec:
    """Immutable validated representation of a merged ``ageval.task/1`` document."""

    format: str
    task_id: str
    description: str | None
    parameters: Mapping[str, object]
    profile_ids: frozenset[str]
    requires_environment: tuple[str, ...]
    limits: TaskLimitsSpec
    artifacts: tuple[PublishableArtifactSpec, ...]
    evaluation: EvaluationSpec
    mcp_servers: tuple[McpServerSpec, ...] = ()
