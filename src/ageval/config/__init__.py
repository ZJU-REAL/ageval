"""Config Core: Dataset resolve + load_and_lock → immutable LockedTaskConfig."""

from ageval.config.dataset import (
    DatasetManifest,
    ResolvedTask,
    list_tasks,
    load_dataset_manifest,
    member_paths_for_digest,
    resolve_task,
)
from ageval.config.errors import ConfigError
from ageval.config.model import LockedTaskConfig, LockSummary
from ageval.config.schema_types import (
    AgentProfileSpec,
    EvaluateHostSpec,
    EvaluationSpec,
    ProfilesSpec,
    TaskLimitsSpec,
    TaskSpec,
)
from ageval.config.shared import validate_shared_layout

__all__ = [
    "AgentProfileSpec",
    "ConfigError",
    "DatasetManifest",
    "EvaluateHostSpec",
    "EvaluationSpec",
    "LockSummary",
    "LockedTaskConfig",
    "ProfilesSpec",
    "ResolvedTask",
    "TaskLimitsSpec",
    "TaskSpec",
    "list_tasks",
    "load_dataset_manifest",
    "member_paths_for_digest",
    "resolve_task",
    "validate_shared_layout",
]
