"""Config Core façade: load, merge, validate, canonicalize, digest, freeze.

This module is the only normative reader of a member ``task.yaml`` (or Harbor
``task.toml``). It composes config validation, Harbor intake, agent overlay
resolution, and plugin extension binding without ever executing package-local
Python or starting an Attempt.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ageval.agents.refs import package_root_from_agent_ref
from ageval.config.capabilities import CapabilityCatalog
from ageval.config.checks import reject_task_env_interpolation
from ageval.config.constants import DEFAULTS
from ageval.config.dataset import load_dataset_manifest
from ageval.config.digest import digest_payload
from ageval.config.env_refs import expand_profile_env_refs
from ageval.config.errors import (
    ERROR_INVALID_OVERRIDE,
    ERROR_INVALID_PACKAGE,
    ERROR_INVALID_SCHEMA,
    ConfigError,
)
from ageval.config.model import (
    LockedTaskConfig,
    ResolutionEntry,
    ResolutionRecord,
    freeze,
)
from ageval.config.overlay_files import assert_overlays_at_lock, overlay_root_for_binding
from ageval.config.overrides import apply_json_pointer, is_allowlisted_override_pointer
from ageval.config.ports import PackageReader
from ageval.config.profiles import (
    JobDocument,
    apply_profile_override,
    assert_nested_model,
    assert_slots_have_no_inline_binding,
    is_profile_override_pointer,
    merge_job_onto_slots,
    project_job_overlay,
)
from ageval.config.provenance import merge_provenance, validate_provenance
from ageval.config.shared import infer_dataset_root_from_task, validate_shared_layout
from ageval.config.validate_common import validate_top_level_layout
from ageval.config.validate_mcp import apply_mcp_overrides, normalize_mcp_servers
from ageval.config.validate_task import (
    collect_resolved_references,
)
from ageval.config.validate_task import (
    validate_task_document as validate_document,
)
from ageval.config.yaml_io import parse_yaml
from ageval.harbor.layout import LAYOUT_HARBOR, require_layout
from ageval.harbor.spec import load_harbor_spec
from ageval.model.errors import ModelConfigError
from ageval.model.pin import rewrite_profile_effort_max
from ageval.plugins import lock_bind
from ageval.plugins.bootstrap import ensure_bootstrapped
from ageval.plugins.capabilities import referenced_acp_user_entries
from ageval.plugins.contrib.acp.lock_overlay import validate_opencode_permission_schema
from ageval.plugins.errors import ExtensionRegistryError, PluginContractError
from ageval.plugins.model_contract import assert_executor_model
from ageval.plugins.options import assert_profile_options
from ageval.plugins.plugin_requires import PluginRequiresError
from ageval.plugins.protocol import intent_from_profile
from ageval.plugins.resolve import resolve as resolve_extensions
from ageval.plugins.slots import ENVIRONMENT


class ConfigCore:
    """Normative Config Core façade."""

    def __init__(self, package_reader: PackageReader) -> None:
        self._reader = package_reader

    def load_and_lock(
        self,
        task_root: Path,
        task_id: str,
        *,
        dataset_id: str,
        dataset_version: str,
        job: JobDocument,
        selected_profile: str | None = None,
        overrides: Mapping[str, object] | None = None,
        mcp_overrides: Mapping[str, Mapping[str, object]] | None = None,
        capabilities: CapabilityCatalog,
        dataset_provenance: Mapping[str, object] | None = None,
        force_build: bool = False,
        layout: str = "ageval",
    ) -> LockedTaskConfig:
        """Read, merge, validate, canonicalize, digest, and freeze one task."""
        layout = require_layout(layout)
        root = self._resolve_root(task_root)
        harbor_refs: dict[str, object] | None = None
        if layout == LAYOUT_HARBOR:
            spec = load_harbor_spec(root, task_id)
            raw: dict[str, object] = spec.document
            harbor_refs = spec.refs
            resolution = [
                ResolutionEntry(source="task.toml", pointer="/", note="harbor task document"),
            ]
        else:
            validate_top_level_layout(self._reader, root)
            self._validate_dataset_shared(root)
            raw = self._read_task_document(root)
            resolution = [
                ResolutionEntry(source="task.yaml", pointer="/", note="task document"),
            ]
        merged = self._apply_defaults(raw, resolution)

        job_doc = copy.deepcopy(job)
        param_overrides = self._split_overrides(overrides, job_doc, resolution)

        slots_raw = merged.get("agent_profiles") or []
        if not isinstance(slots_raw, list):
            raise ConfigError(
                ERROR_INVALID_SCHEMA, "agent_profiles must be a list", location="/agent_profiles"
            )
        assert_slots_have_no_inline_binding(slots_raw)
        if slots_raw:
            self._expand_profile_env_refs(job_doc)
            self._assert_overlays(job_doc, task_root=root)
            merged["agent_profiles"] = merge_job_onto_slots(
                slots_raw, job_doc, selected_profile=selected_profile
            )
            resolution.append(
                ResolutionEntry(
                    source="profiles.yaml",
                    pointer="/agent_profiles",
                    note="job agent profiles bound onto role slots",
                )
            )
        else:
            merged["agent_profiles"] = []

        for pointer, value in param_overrides.items():
            apply_json_pointer(merged, pointer, value)
            resolution.append(
                ResolutionEntry(source="cli-override", pointer=pointer, note="explicit override")
            )

        if mcp_overrides:
            merged["mcp_servers"] = apply_mcp_overrides(merged.get("mcp_servers"), mcp_overrides)
            for server_name in sorted(mcp_overrides):
                resolution.append(
                    ResolutionEntry(
                        source="mcp-override",
                        pointer=f"/mcp_servers/{server_name}",
                        note="explicit MCP server override",
                    )
                )

        task_spec = validate_document(
            self._reader,
            merged,
            task_id=task_id,
            root=root,
            capabilities=capabilities,
            require_task_scripts=layout != LAYOUT_HARBOR,
        )
        mcp_rows = tuple(freeze(row) for row in normalize_mcp_servers(task_spec.mcp_servers))
        resolved_refs: dict[str, object] = dict(
            collect_resolved_references(self._reader, merged, root)
        )
        if harbor_refs is not None:
            resolved_refs.update(harbor_refs)
            params_obj = merged.get("parameters")
            if isinstance(params_obj, dict) and params_obj.get("docker_image"):
                resolved_refs.pop("environment_dockerfile", None)
            if resolved_refs.get("evaluation_environments"):
                if job_doc.environment != "docker":
                    raise ConfigError(
                        ERROR_INVALID_SCHEMA,
                        "a separate Harbor verifier requires environment: docker",
                        location="/environment",
                    )
                job_doc.evaluate_host["isolated"] = True
        _apply_evaluate_job(job_doc, resolved_refs)
        resolution.append(
            ResolutionEntry(
                source="package-files",
                pointer="/resolved_references",
                note="entrypoints and recipes recognized from shipped files",
            )
        )

        provenance = self._effective_provenance(merged, dataset_provenance, resolution)
        raw_profiles = merged["agent_profiles"]
        profiles_rows: list[Any] = list(raw_profiles) if isinstance(raw_profiles, list) else []
        _rewrite_effort_max(profiles_rows)
        role_ids = [
            str(row.get("id"))
            for row in profiles_rows
            if isinstance(row, dict) and row.get("id") is not None
        ]
        job_overlay = project_job_overlay(
            {
                rid: row
                for rid, row in (
                    (str(r.get("id")), r) for r in profiles_rows if isinstance(r, dict)
                )
            },
            environment=job_doc.environment,
            environment_options=job_doc.environment_options,
            evaluate_host=job_doc.evaluate_host,
            role_ids=role_ids,
        )
        # Before the environment starts. A v2-only OpenCode pin must not lock
        # a disposable run that would then write a rejected permission object.
        validate_opencode_permission_schema(job_overlay)
        req_obj = merged.get("requires")
        extension_bindings = self._resolve_extension_bindings(
            profiles_rows,
            environment=job_doc.environment,
            requires=_required_capabilities(
                req_obj if isinstance(req_obj, Mapping) else {}, resolved_refs
            ),
            environment_options=job_doc.environment_options,
        )
        if extension_bindings:
            resolution.append(
                ResolutionEntry(
                    source="extension_registry",
                    pointer="/extension_bindings",
                    note="resolved exclusive winners, chains, services and inject",
                )
            )

        user_entries = referenced_acp_user_entries(profiles_rows)
        provisional = LockedTaskConfig(
            digest="",
            format=str(merged["format"]),
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            task_id=str(merged["task_id"]),
            environment=job_doc.environment,
            profile=selected_profile,
            agent_profiles=tuple(freeze(row) for row in profiles_rows),
            parameters=freeze(merged.get("parameters") or {}),
            requires=freeze(merged.get("requires") or {}),
            limits=freeze(merged["limits"]),
            artifacts=freeze(merged["artifacts"]),
            evaluation=freeze(merged["evaluation"]),
            resolution=ResolutionRecord(entries=tuple(resolution)),
            resolved_references=freeze(resolved_refs),
            provenance=freeze(provenance) if provenance is not None else None,
            job_overlay=freeze(job_overlay),
            extension_bindings=freeze(extension_bindings) if extension_bindings else None,
            force_build=force_build,
            acp_user_entries=freeze(user_entries) if user_entries is not None else None,
            mcp_servers=mcp_rows,
        )
        return LockedTaskConfig(
            digest=digest_payload(provisional.canonical_payload()),
            format=provisional.format,
            dataset_id=provisional.dataset_id,
            dataset_version=provisional.dataset_version,
            task_id=provisional.task_id,
            environment=provisional.environment,
            profile=provisional.profile,
            agent_profiles=provisional.agent_profiles,
            parameters=provisional.parameters,
            requires=provisional.requires,
            limits=provisional.limits,
            artifacts=provisional.artifacts,
            evaluation=provisional.evaluation,
            resolution=provisional.resolution,
            resolved_references=provisional.resolved_references,
            provenance=provisional.provenance,
            job_overlay=provisional.job_overlay,
            extension_bindings=provisional.extension_bindings,
            force_build=provisional.force_build,
            acp_user_entries=provisional.acp_user_entries,
            mcp_servers=provisional.mcp_servers,
        )

    # --- steps ---------------------------------------------------------------

    def _resolve_root(self, task_root: Path) -> Path:
        try:
            return self._reader.resolve_root(task_root)
        except (OSError, FileNotFoundError) as exc:
            raise ConfigError(
                ERROR_INVALID_PACKAGE,
                f"cannot open task root: {task_root}",
                location=str(task_root),
            ) from exc

    def _validate_dataset_shared(self, root: Path) -> None:
        dataset_root = infer_dataset_root_from_task(root)
        if dataset_root is None:
            return
        manifest = load_dataset_manifest(dataset_root)
        validate_shared_layout(dataset_root, tasks_root=manifest.tasks_root)

    def _read_task_document(self, root: Path) -> dict[str, object]:
        if not self._reader.exists(root, "task.yaml"):
            raise ConfigError(
                ERROR_INVALID_PACKAGE,
                "task.yaml not found",
                location="task.yaml",
            )
        try:
            text = self._reader.read_text(root, "task.yaml")
        except (OSError, ValueError) as exc:
            raise ConfigError(
                ERROR_INVALID_PACKAGE,
                f"cannot read task.yaml: {exc}",
                location="task.yaml",
            ) from exc
        doc = dict(parse_yaml(text))
        reject_task_env_interpolation(doc, what="task.yaml")
        return doc

    @staticmethod
    def _apply_defaults(
        raw: dict[str, object],
        resolution: list[ResolutionEntry],
    ) -> dict[str, object]:
        merged = copy.deepcopy(raw)
        for key, default_value in DEFAULTS.items():
            if merged.get(key) is None:
                merged[key] = copy.deepcopy(default_value)
                resolution.append(
                    ResolutionEntry(source="default", pointer=f"/{key}", note="explicit default")
                )
            elif isinstance(default_value, dict) and isinstance(merged.get(key), dict):
                section = merged[key]
                assert isinstance(section, dict)
                for d_key, d_val in default_value.items():
                    if d_key not in section:
                        section[d_key] = copy.deepcopy(d_val)
                        resolution.append(
                            ResolutionEntry(
                                source="default",
                                pointer=f"/{key}/{d_key}",
                                note="explicit default",
                            )
                        )
        return merged

    @staticmethod
    def _split_overrides(
        overrides: Mapping[str, object] | None,
        job: JobDocument,
        resolution: list[ResolutionEntry],
    ) -> dict[str, object]:
        """Job axis overrides go to the job document; the rest stay parameters."""
        param_overrides: dict[str, object] = {}
        for pointer, value in (overrides or {}).items():
            pointer_s = str(pointer)
            if not is_allowlisted_override_pointer(pointer_s):
                raise ConfigError(
                    ERROR_INVALID_OVERRIDE,
                    f"pointer not allowlisted for override: {pointer_s}",
                    location=pointer_s,
                )
            if is_profile_override_pointer(pointer_s):
                apply_profile_override(job, pointer_s, value)
                resolution.append(
                    ResolutionEntry(
                        source="cli-override",
                        pointer=pointer_s,
                        note="job profile override",
                    )
                )
            else:
                param_overrides[pointer_s] = value
        return param_overrides

    @staticmethod
    def _assert_overlays(job: JobDocument, *, task_root: Path) -> None:
        """A declared overlay must exist and must not carry a secret."""
        dataset_root = infer_dataset_root_from_task(task_root)
        for role_id, row in job.profiles.items():
            assert_overlays_at_lock(
                overlay_root_for_binding(
                    row, dataset_root, resolve_agent_root=package_root_from_agent_ref
                ),
                row,
                location=f"/agent_profiles/{role_id}/overlays",
            )

    @staticmethod
    def _expand_profile_env_refs(job: JobDocument) -> None:
        for role_id, row in job.profiles.items():
            expand_profile_env_refs(row, location=f"/agent_profiles/{role_id}")

    @staticmethod
    def _effective_provenance(
        merged: dict[str, object],
        dataset_provenance: Mapping[str, object] | None,
        resolution: list[ResolutionEntry],
    ) -> dict[str, object] | None:
        task_prov_raw = merged.get("provenance")
        task_prov: dict[str, object] | None = None
        if task_prov_raw is not None:
            task_prov = dict(validate_provenance(task_prov_raw, location="/provenance"))
            resolution.append(
                ResolutionEntry(source="task.yaml", pointer="/provenance", note="task provenance")
            )
        dataset_prov: dict[str, object] | None = None
        if dataset_provenance is not None:
            dataset_prov = dict(
                validate_provenance(dict(dataset_provenance), location="dataset:/provenance")
            )
            if task_prov is None:
                resolution.append(
                    ResolutionEntry(
                        source="dataset",
                        pointer="/provenance",
                        note="dataset default provenance",
                    )
                )
        combined = merge_provenance(dataset=dataset_prov, task=task_prov)
        return dict(combined) if combined is not None else None

    @staticmethod
    def _resolve_extension_bindings(
        profiles_rows: Sequence[Mapping[str, Any]],
        *,
        environment: str,
        requires: Mapping[str, Any],
        environment_options: Mapping[str, Any] | None = None,
    ) -> dict[str, dict[str, object]] | None:
        """Resolve the slot / service / inject graph per profile. Fails closed."""
        try:
            registry = ensure_bootstrapped()
        except PluginRequiresError as exc:
            raise ConfigError(exc.kind, str(exc), location="/agent_profiles") from exc

        out: dict[str, dict[str, object]] = {}
        rows = list(profiles_rows) or [{}]
        for profile in rows:
            pid = str(profile.get("id") or "").strip()
            where = f"/agent_profiles/{pid}" if pid else "/agent_profiles"
            assert_nested_model(profile, location=where)
            intent = intent_from_profile(
                profile,
                environment=environment,
                environment_options=environment_options,
                requires=requires,
            )
            intent.profile_id = pid
            try:
                graph = resolve_extensions(intent, registry, materialize=True)
            except PluginContractError:
                raise
            except ExtensionRegistryError as exc:
                where = f"/agent_profiles/{pid}/extension_bindings" if pid else "/requires"
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    f"extension resolve failed for profile {pid!r}: {exc}"
                    if pid
                    else f"the box this job selected cannot run this task: {exc}",
                    location=where,
                ) from exc
            assert_executor_model(profile, graph, registry)
            assert_profile_options(profile, graph, registry, location=where)
            out[pid] = dict(lock_bind.extension_graph_to_lock(graph))
        return out or None


def _rewrite_effort_max(profiles_rows: list[Any]) -> None:
    """Store the pin's highest effort tier when a profile wrote ``max``."""
    for row in profiles_rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("id") or "").strip()
        where = f"/agent_profiles/{pid}/model/reasoning/effort" if pid else "/agent_profiles"
        try:
            rewrite_profile_effort_max(row)
        except ModelConfigError as exc:
            raise ConfigError("model_config", exc.message, location=where) from exc


_ISOLATED_EVALUATE_KINDS = frozenset({"docker"})
_EGRESS_KINDS = frozenset({"docker"})


def _apply_evaluate_job(job: JobDocument, resolved_refs: dict[str, object]) -> None:
    """Fail closed on isolated / egress; ignore evaluate recipes when omitted."""
    isolated = bool(job.evaluate_host.get("isolated"))
    named = resolved_refs.get("evaluation_environments")
    if named:
        if not isolated:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation.environments requires evaluate_host.isolated",
                location="/evaluate_host",
            )
        if job.environment not in _ISOLATED_EVALUATE_KINDS:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluation.environments requires environment: docker",
                location="/evaluate_host",
            )
        resolved_refs.pop("environment_evaluate_dockerfile", None)
        resolved_refs.pop("evaluation_docker_image", None)
    elif not isolated:
        resolved_refs.pop("environment_evaluate_dockerfile", None)
        resolved_refs.pop("evaluation_docker_image", None)
        resolved_refs.pop("evaluation_environments", None)
    else:
        if job.environment not in _ISOLATED_EVALUATE_KINDS:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluate_host.isolated requires environment: docker",
                location="/evaluate_host",
            )
        has_recipe = bool(resolved_refs.get("environment_evaluate_dockerfile")) or bool(
            resolved_refs.get("evaluation_docker_image")
        )
        if not has_recipe:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "evaluate_host.isolated requires environment/evaluate.Dockerfile "
                "or evaluation.docker_image",
                location="/evaluate_host",
            )
    _require_docker_egress_keys(
        job.environment,
        job.environment_options,
        location="/environment_options",
    )
    scoring_options = job.evaluate_host.get("environment_options")
    if not scoring_options:
        return
    if not isolated:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "evaluate_host.environment_options requires evaluate_host.isolated: true",
            location="/evaluate_host/environment_options",
        )
    _require_docker_egress_keys(
        job.environment,
        scoring_options,
        location="/evaluate_host/environment_options",
    )


def _require_docker_egress_keys(kind: str, options: Mapping[str, Any], *, location: str) -> None:
    for key in ("egress", "egress_allow"):
        if key not in options:
            continue
        if kind in _EGRESS_KINDS:
            continue
        pointer = f"{location}/{key}"
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"{pointer.lstrip('/').replace('/', '.')} requires environment: docker",
            location=pointer,
        )


def _required_capabilities(
    requires: Mapping[str, Any],
    resolved_refs: Mapping[str, Any],
) -> dict[str, tuple[str, ...]]:
    """Capabilities the box must deliver, from the task and from what it ships."""
    wanted: dict[str, list[str]] = {}
    for service, names in requires.items():
        if isinstance(names, (list, tuple)):
            wanted[str(service)] = [str(name) for name in names]
    if resolved_refs.get("environment_compose"):
        box = wanted.setdefault(ENVIRONMENT, [])
        if "compose" not in box:
            box.append("compose")
    return {service: tuple(names) for service, names in wanted.items()}
