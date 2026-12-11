"""Document and package layout validation façade for Config Core."""

from __future__ import annotations

from ageval.config.validate_common import assert_json_compatible, validate_top_level_layout
from ageval.config.validate_dataset import parse_dataset_manifest, validate_dataset_id
from ageval.config.validate_evaluation import (
    EVALUATION_ENVIRONMENT_KEYS,
    EVALUATION_KEYS,
    collect_evaluation_environments,
    normalize_collect,
    validate_evaluation,
    validate_evaluation_environments,
)
from ageval.config.validate_profiles import (
    validate_acp_profile,
    validate_profile_routing,
    validate_task_profiles,
)
from ageval.config.validate_task import (
    ALLOWED_LIMIT_KEYS,
    ALLOWED_TASK_KEYS,
    PUBLISHABLE_KEYS,
    PUBLISHABLE_KINDS,
    collect_resolved_references,
    reject_retired_keys,
    validate_artifacts,
    validate_limits,
    validate_parameter_model_refs,
    validate_requires,
)
from ageval.config.validate_task import (
    validate_task_document as validate_document,
)

__all__ = [
    "ALLOWED_LIMIT_KEYS",
    "ALLOWED_TASK_KEYS",
    "EVALUATION_ENVIRONMENT_KEYS",
    "EVALUATION_KEYS",
    "PUBLISHABLE_KEYS",
    "PUBLISHABLE_KINDS",
    "assert_json_compatible",
    "collect_evaluation_environments",
    "collect_resolved_references",
    "normalize_collect",
    "parse_dataset_manifest",
    "reject_retired_keys",
    "validate_acp_profile",
    "validate_artifacts",
    "validate_dataset_id",
    "validate_document",
    "validate_evaluation",
    "validate_evaluation_environments",
    "validate_limits",
    "validate_parameter_model_refs",
    "validate_profile_routing",
    "validate_requires",
    "validate_task_profiles",
    "validate_top_level_layout",
]
