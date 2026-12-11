"""Unit tests for strongly typed config specs and decomposed config submodules."""

from __future__ import annotations

from pathlib import Path

import pytest

from ageval.config.errors import ConfigError
from ageval.config.package_fs import LocalPackageReader
from ageval.config.profile_egress import (
    authored_egress_hosts,
    parse_evaluate_host,
    parse_evaluate_host_spec,
    validate_egress,
)
from ageval.config.profile_inspect import (
    display_labels_from_overlay,
    environment_from_overlay,
    project_job_overlay,
    reasoning_effort_from_overlay,
    secret_free_options,
)
from ageval.config.profile_overrides import (
    apply_profile_override,
    is_profile_override_pointer,
    require_upstream_stall_seconds,
)
from ageval.config.profiles import parse_job_mapping
from ageval.config.schema_types import (
    AgentProfileSpec,
    EvaluateHostSpec,
    ProfilesSpec,
    TaskSpec,
)
from ageval.config.validate_common import assert_json_compatible, validate_top_level_layout
from ageval.config.validate_dataset import parse_dataset_manifest, validate_dataset_id
from ageval.config.validate_evaluation import normalize_collect, validate_evaluation
from ageval.config.validate_profiles import validate_profile_routing
from ageval.config.validate_task import (
    collect_resolved_references,
    validate_artifacts,
    validate_limits,
    validate_requires,
    validate_task_document,
)
from ageval.plugins.capabilities import DeclarationCapabilityCatalog


def test_job_document_to_spec_is_immutable() -> None:
    job = parse_job_mapping(
        {
            "format": "ageval.profiles/1",
            "environment": "docker",
            "environment_options": {"egress": "llm", "egress_allow": ["Api.OpenAI.com."]},
            "evaluate_host": {
                "isolated": True,
                "environment_options": {"network": "none"},
            },
            "agent_profiles": {
                "*": {
                    "executor": "openai-http",
                    "model": {"id": "gpt-4.1-mini", "reasoning": {"effort": "high"}},
                    "options": {"temperature": 0.1},
                    "overlays": ["overlays/prompt.md"],
                }
            },
        },
        location="profiles.yaml",
    )

    spec = job.to_spec()
    assert isinstance(spec, ProfilesSpec)
    assert spec.environment == "docker"
    assert spec.environment_options["egress_allow"] == ["api.openai.com"]
    assert spec.evaluate_host == EvaluateHostSpec(
        isolated=True,
        environment_options={"network": "none"},
    )
    assert spec.evaluate_host.to_dict() == {
        "isolated": True,
        "environment_options": {"network": "none"},
    }

    solver = spec.profile_for("solver")
    assert isinstance(solver, AgentProfileSpec)
    assert solver.role_id == "*"
    assert solver.executor == "openai-http"
    assert solver.overlays == ("overlays/prompt.md",)
    assert spec.profile_for("solver", selected="missing") is None

    with pytest.raises(TypeError):
        spec.profiles["solver"] = solver  # type: ignore[index]


def test_profile_egress_helpers() -> None:
    opts: dict[str, object] = {"egress": "llm", "egress_allow": ["B.Example.COM", "a.example.com"]}
    validate_egress(opts, location="/environment_options")
    assert authored_egress_hosts(opts) == ["a.example.com", "b.example.com"]

    parsed_dict = parse_evaluate_host(
        {"isolated": True, "environment_options": {"python_version": "3.12"}},
        location="/evaluate_host",
    )
    assert parsed_dict == {
        "isolated": True,
        "environment_options": {"python_version": "3.12"},
    }
    parsed_spec = parse_evaluate_host_spec(None, location="/evaluate_host")
    assert parsed_spec.isolated is False
    assert dict(parsed_spec.environment_options) == {}


def test_profile_inspect_and_overrides() -> None:
    assert secret_free_options({"entry": "pi", "command": ["x"], "_priv": 1}) == {"entry": "pi"}
    assert is_profile_override_pointer("/agent_profiles/solver/model/reasoning/effort") is True
    assert is_profile_override_pointer("/agent_profiles/solver/options/command") is False
    assert require_upstream_stall_seconds(30, location="/opt") == 30

    job = parse_job_mapping(
        {
            "format": "ageval.profiles/1",
            "environment": "local",
            "agent_profiles": {
                "solver": {
                    "executor": "openai-http",
                    "model": {"id": "gpt-4.1-mini"},
                    "label": "Solver",
                }
            },
        }
    )
    apply_profile_override(job, "/agent_profiles/solver/model/reasoning/effort", "medium")
    overlay = project_job_overlay(job.profiles, environment=job.environment)
    assert display_labels_from_overlay(overlay) == ("Solver", "gpt-4.1-mini")
    assert reasoning_effort_from_overlay(overlay) == "medium"
    assert environment_from_overlay(overlay) == "local"


def test_validate_task_document_returns_typed_task_spec(tmp_path: Path) -> None:
    pkg = tmp_path / "demo"
    pkg.mkdir()
    (pkg / "run.py").write_text("async def run(ctx): pass\n", encoding="utf-8")
    (pkg / "evaluator.py").write_text("def evaluate(i): return {}\n", encoding="utf-8")
    (pkg / "environment").mkdir()
    (pkg / "environment" / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")

    doc: dict[str, object] = {
        "format": "ageval.task/1",
        "task_id": "demo",
        "description": "typed task",
        "parameters": {"seed": 7, "active_profile": "solver"},
        "agent_profiles": [
            {
                "id": "solver",
                "executor": "openai-http",
                "model": {"id": "gpt-4.1-mini"},
                "api_key": "OPENAI_API_KEY",
                "base_url": "https://api.openai.com/v1",
            }
        ],
        "requires": {"environment": ["exec"]},
        "limits": {
            "wall_time_seconds": 60,
            "environment_seconds": 120,
            "evaluate_seconds": 90,
            "agent_invocations": 1,
            "agent_concurrency": 1,
        },
        "artifacts": {
            "publishable": [
                {"id": "out", "path": "out/result.txt", "kind": "file"},
                {"id": "logs", "path": "logs", "kind": "tree", "exclude": ["*.tmp"]},
            ]
        },
        "evaluation": {
            "entrypoint": "evaluator:evaluate",
            "inputs": [{"artifact": "out", "target": "result.txt"}],
            "collect": [{"path": "/workspace/out", "timeout_sec": 10.0}],
        },
    }

    reader = LocalPackageReader()
    validate_top_level_layout(reader, pkg)
    spec = validate_task_document(
        reader,
        doc,
        task_id="demo",
        root=pkg,
        capabilities=DeclarationCapabilityCatalog(),
    )
    assert isinstance(spec, TaskSpec)
    assert spec.task_id == "demo"
    assert spec.profile_ids == frozenset({"solver"})
    assert spec.requires_environment == ("exec",)
    assert spec.limits.wall_time_seconds == 60
    assert spec.limits.agent_concurrency == 1
    assert [a.id for a in spec.artifacts] == ["out", "logs"]
    assert spec.artifacts[1].exclude == ("*.tmp",)
    assert spec.evaluation.entrypoint == "evaluator:evaluate"
    assert spec.evaluation.collect == ({"path": "/workspace/out", "timeout_sec": 10},)

    refs = collect_resolved_references(reader, doc, pkg)
    assert refs.get("environment_dockerfile") == "environment/Dockerfile"
    assert refs.get("evaluation_collect") == [{"path": "/workspace/out", "timeout_sec": 10}]
    assert [row["id"] for row in refs["artifacts"]] == ["out", "logs"]


def test_validate_submodules_reject_invalid_shapes(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        assert_json_compatible({1: "bad"}, "/parameters")
    with pytest.raises(ConfigError):
        validate_profile_routing({"api_key": "sk-secretvalue123456"}, loc="/agent_profiles/0")
    with pytest.raises(ConfigError):
        validate_limits({"agent_concurrency": 0})
    with pytest.raises(ConfigError):
        validate_requires({"environment": ["not-a-capability"]})
    with pytest.raises(ConfigError):
        validate_artifacts({"publishable": [{"id": "a", "path": "a.txt", "exclude": ["*.tmp"]}]})
    with pytest.raises(ConfigError):
        normalize_collect([{"exclude": ["*.pyc"]}])
    with pytest.raises(ConfigError):
        validate_evaluation(
            {"inputs": [{"artifact": "missing"}]},
            artifact_ids=set(),
            reader=LocalPackageReader(),
            root=tmp_path,
        )


def test_validate_dataset_manifest_parser() -> None:
    validate_dataset_id("org/demo-dataset")
    manifest = parse_dataset_manifest(
        {
            "format": "ageval.dataset/1",
            "dataset_id": "org/demo-dataset",
            "version": "1.0.0",
            "tasks": {"root": "tasks"},
            "defaults": {"max_concurrent_tasks": 4},
            "provenance": {"kind": "original"},
        }
    )
    assert manifest.dataset_id == "org/demo-dataset"
    assert manifest.defaults is not None and manifest.defaults.max_concurrent_tasks == 4
    assert manifest.provenance == {"kind": "original"}
