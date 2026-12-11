"""Declarative HTTP route table and dispatcher for the local Viewer API."""

from __future__ import annotations

from dataclasses import dataclass

from ageval.viewer import handlers_catalog, handlers_datasets, handlers_jobs, handlers_shares
from ageval.viewer.request import JsonResponse, RouteHandler, ViewerRequest, error_json


@dataclass(frozen=True, slots=True)
class Route:
    """Declarative route specification matched by method and segmented path."""

    method: str
    segments: tuple[str, ...]
    handler: RouteHandler

    def match(self, parts: list[str]) -> dict[str, str] | None:
        if len(parts) != len(self.segments):
            return None
        params: dict[str, str] = {}
        for spec, actual in zip(self.segments, parts, strict=True):
            if spec.startswith("{") and spec.endswith("}"):
                params[spec[1:-1]] = actual
            elif spec != actual:
                return None
        return params


def _route(method: str, template: str, handler: RouteHandler) -> Route:
    segments = tuple(part for part in template.split("/") if part)
    return Route(method=method, segments=segments, handler=handler)


ROUTES: tuple[Route, ...] = (
    # Health, session, datasets
    _route("GET", "/api/health", handlers_datasets.health),
    _route("GET", "/api/session", handlers_datasets.session_info),
    _route("GET", "/api/datasets", handlers_datasets.list_datasets),
    _route("GET", "/api/datasets/{key}", handlers_datasets.dataset_package),
    _route("GET", "/api/datasets/{key}/tree", handlers_datasets.dataset_tree),
    _route("GET", "/api/datasets/{key}/file", handlers_datasets.dataset_file),
    # Catalog (plugins & agents)
    _route("GET", "/api/plugins", handlers_catalog.list_plugins),
    _route("GET", "/api/plugins/package", handlers_catalog.plugin_package),
    _route("GET", "/api/plugins/tree", handlers_catalog.plugin_tree),
    _route("GET", "/api/plugins/file", handlers_catalog.plugin_file),
    _route("GET", "/api/agents", handlers_catalog.list_agents),
    _route("GET", "/api/agents/package", handlers_catalog.agent_package),
    _route("GET", "/api/agents/tree", handlers_catalog.agent_tree),
    _route("GET", "/api/agents/file", handlers_catalog.agent_file),
    # Jobs & snapshot shares
    _route("GET", "/api/jobs", handlers_jobs.list_jobs),
    _route("GET", "/api/jobs/{job_id}", handlers_jobs.get_job),
    _route("GET", "/api/jobs/{job_id}/delete-preview", handlers_jobs.delete_preview),
    _route("GET", "/api/jobs/{job_id}/share", handlers_shares.share_status),
    _route("POST", "/api/jobs/{job_id}/share", handlers_shares.share_create),
    _route("DELETE", "/api/jobs/{job_id}/share", handlers_shares.share_delete),
    _route("DELETE", "/api/jobs/{job_id}", handlers_jobs.delete_job),
    # Job overlays
    _route("GET", "/api/jobs/{job_id}/overlays", handlers_jobs.list_overlays),
    _route("GET", "/api/jobs/{job_id}/overlays/file", handlers_jobs.read_overlay_file),
    # Job tasks & trials
    _route("GET", "/api/jobs/{job_id}/tasks/{task_id}", handlers_jobs.get_task),
    _route("GET", "/api/jobs/{job_id}/tasks/{task_id}/trials", handlers_jobs.list_task_trials),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}",
        handlers_jobs.get_trial,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/tree",
        handlers_jobs.trial_tree,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/file",
        handlers_jobs.trial_file,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/trajectory",
        handlers_jobs.trial_trajectory,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/observation",
        handlers_jobs.trial_observation,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/checks",
        handlers_jobs.trial_checks,
    ),
    _route(
        "GET",
        "/api/jobs/{job_id}/tasks/{task_id}/trials/{run_id}/package-file",
        handlers_jobs.trial_package_file,
    ),
)


def dispatch_api(req: ViewerRequest) -> JsonResponse:
    """Dispatch an ``/api/...`` request against ``ROUTES``."""
    path = req.path
    # Preserve explicit empty-id 404 messages on trailing-slash collection prefixes.
    if (
        req.method == "GET"
        and path.startswith("/api/datasets/")
        and not [p for p in path[len("/api/datasets/") :].split("/") if p]
    ):
        return error_json(404, "not_found", "dataset key required")
    if (
        req.method == "GET"
        and path.startswith("/api/jobs/")
        and not [p for p in path[len("/api/jobs/") :].split("/") if p]
    ):
        return error_json(404, "not_found", "job id required")

    parts = [part for part in path.split("/") if part]
    for route in ROUTES:
        if route.method != req.method:
            continue
        params = route.match(parts)
        if params is not None:
            return route.handler(req, params)

    if req.method == "GET" and path.startswith("/api/datasets/"):
        return error_json(404, "not_found", "unknown dataset API path")
    if req.method in {"GET", "DELETE"} and path.startswith("/api/jobs/"):
        return error_json(404, "not_found", "unknown jobs API path")
    return error_json(404, "not_found", "unknown API path")
