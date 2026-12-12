"""Fetch, list, and export profiles for Attempt and Suite results."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ageval.application.registry_ops.results_inspect import (
    AttemptDownloadResult,
    ExportProfilesResult,
    ItemsListResult,
    SuiteListResult,
    load_suite_summary,
    local_suite_item,
    resolve_suite_dir,
)
from ageval.application.suite import document as suite_document
from ageval.config.errors import ConfigError
from ageval.evidence.index import EvidenceIndex, IndexedSuite
from ageval.evidence.locators import default_suite_runs_root
from ageval.registry.client import RegistryError
from ageval.registry.resolve import resolve_dataset_root
from ageval.registry.results_archive import extract_attempt_archive, extract_suite_archive

ClientFactory = Callable[..., Any]


def get_attempt_result(
    client_factory: ClientFactory,
    run_id: str,
    *,
    out_dir: Path,
    registry_url: str | None = None,
) -> AttemptDownloadResult:
    """Download attempt bundle and extract under *out_dir*."""
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        meta = client.get_attempt(run_id)
        dest = out_dir.expanduser().resolve(strict=False)
        archive_path = dest / f"{run_id}.tar.gz"
        client.fetch_attempt_content(run_id, dest=archive_path)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc

    run_path = extract_attempt_archive(archive_path, dest)
    archive_path.unlink(missing_ok=True)
    return {
        "ok": True,
        "run_id": run_id,
        "dataset_id": meta.get("dataset_id"),
        "blob_digest": meta.get("blob_digest"),
        "out": str(run_path),
        "meta": meta,
    }


def list_attempt_results(
    client_factory: ClientFactory,
    *,
    dataset_id: str | None = None,
    registry_url: str | None = None,
) -> ItemsListResult:
    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        items = client.list_attempts(dataset_id=dataset_id)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, "items": items, "count": len(items)}


def get_suite_result(
    client_factory: ClientFactory,
    suite_run_id: str,
    *,
    out_dir: Path | None = None,
    local: Path | str | None = None,
    registry_url: str | None = None,
) -> dict[str, Any]:
    """Fetch suite result meta (+ optional archive extract)."""
    if local is not None:
        root = resolve_dataset_root(local)
        suite_dir = resolve_suite_dir(root, suite_run_id)
        summary = load_suite_summary(suite_dir)
        item = local_suite_item(summary, suite_dir=suite_dir)
        return {"ok": True, **item}

    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        meta = client.get_suite(suite_run_id)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc

    result: dict[str, Any] = {"ok": True, "source": "registry", **meta}
    if out_dir is not None:
        dest = out_dir.expanduser().resolve(strict=False)
        archive_path = dest / f"{suite_run_id}.tar.gz"
        try:
            client.fetch_suite_content(suite_run_id, dest=archive_path)
        except RegistryError as exc:
            raise ConfigError(exc.code, exc.message, location="registry") from exc
        suite_path = extract_suite_archive(archive_path, dest)
        archive_path.unlink(missing_ok=True)
        result["out"] = str(suite_path)
        overlay = meta.get("job_overlay")
        if isinstance(overlay, dict) and overlay:
            from ageval.config.profiles import (
                job_overlay_to_profiles_document,
                write_profiles_yaml,
            )

            profiles_path = suite_path / "profiles.from-suite.yaml"
            write_profiles_yaml(profiles_path, job_overlay_to_profiles_document(overlay))
            result["profiles_path"] = str(profiles_path)
    return result


def export_suite_profiles(
    client_factory: ClientFactory,
    suite_run_id: str,
    *,
    out: Path,
    local: Path | str | None = None,
    registry_url: str | None = None,
) -> ExportProfilesResult:
    """Export secret-free job_overlay as a re-runnable ``profiles.yaml`` (#59)."""
    from ageval.config.profiles import job_overlay_to_profiles_document, write_profiles_yaml

    meta = get_suite_result(client_factory, suite_run_id, local=local, registry_url=registry_url)
    overlay = meta.get("job_overlay")
    if not isinstance(overlay, dict) or not overlay:
        raise ConfigError(
            "missing_reference",
            "suite has no job_overlay (re-run suite after #59 or upload with binding)",
            location=suite_run_id,
        )
    document = job_overlay_to_profiles_document(overlay)
    dest = out.expanduser().resolve(strict=False)
    write_profiles_yaml(dest, document)
    return {
        "ok": True,
        "suite_run_id": suite_run_id,
        "profiles_path": str(dest),
        "job_overlay": overlay,
        "source": meta.get("source") or ("local" if local else "registry"),
        "note": "re-run with: ageval run <dataset> --profiles "
        + str(dest)
        + " (fill .env locators locally; secrets never in overlay)",
    }


def _project_suite_metrics(
    summary: Mapping[str, object],
) -> tuple[Mapping[str, object], list[dict[str, object]]]:
    metrics, refs = suite_document.metrics_and_refs(dict(summary))
    return metrics, [dict(ref) for ref in refs]


def _local_suite_item_from_index(row: IndexedSuite, *, suite_dir: Path) -> dict[str, object]:
    metrics: dict[str, object] = (
        dict(row.metrics)
        if isinstance(row.metrics, dict) and row.metrics
        else {
            "pass_rate": 0.0,
            "mean_score": 0.0,
            "n_tasks": 0,
            "n_pass": 0,
            "n_fail": 0,
            "n_error": 0,
            "missing_score_as": 0.0,
        }
    )
    item: dict[str, object] = {
        "suite_run_id": row.suite_run_id or row.dir_name,
        "dataset_id": row.dataset_id,
        "dataset_version": row.dataset_version,
        "visibility": "local",
        "pass_rate": metrics.get("pass_rate"),
        "mean_score": metrics.get("mean_score"),
        "metrics": metrics,
        "task_refs": [dict(ref) for ref in row.task_refs],
        "agent_label": row.agent_label,
        "model_label": row.model_label,
        "exit_code": row.exit_code,
        "summary_path": str(suite_dir / "summary.json"),
        "source": "local",
        "note": "per-task evaluator verdicts only; no suite-level PASS",
        "actors_summary": [dict(a) for a in row.actors_summary],
    }
    if row.config_fingerprint:
        item["config_fingerprint"] = row.config_fingerprint
    if row.config_homogeneous is not None:
        item["config_homogeneous"] = row.config_homogeneous
    if row.job_overlay:
        item["job_overlay"] = dict(row.job_overlay)
    if row.plugins:
        item["plugins"] = [dict(p) for p in row.plugins]
    return item


def list_suite_results(
    client_factory: ClientFactory,
    *,
    dataset_id: str | None = None,
    local: Path | str | None = None,
    registry_url: str | None = None,
) -> SuiteListResult:
    """List suite results from registry, or local ``.ageval/suite-runs/`` when *local* set."""
    if local is not None:
        root = resolve_dataset_root(local)
        suite_root = default_suite_runs_root(root)
        rows = EvidenceIndex(root).list_suites(
            metrics_projector=_project_suite_metrics,
            dataset_id=dataset_id,
            summary_only=True,
        )
        items: list[Any] = [
            _local_suite_item_from_index(row, suite_dir=suite_root / row.dir_name) for row in rows
        ]
        return {"ok": True, "items": items, "count": len(items), "source": "local"}

    client = client_factory(registry_url=registry_url, require_token=True, accept_results_url=True)
    try:
        items = client.list_suites(dataset_id=dataset_id)
    except RegistryError as exc:
        raise ConfigError(exc.code, exc.message, location="registry") from exc
    return {"ok": True, "items": items, "count": len(items), "source": "registry"}
