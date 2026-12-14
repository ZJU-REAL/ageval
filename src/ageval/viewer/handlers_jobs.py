"""Viewer HTTP handlers for local jobs, overlays, tasks, and trials."""

from __future__ import annotations

from collections.abc import Mapping

from ageval.application.composition import build_local_jobs_commands
from ageval.config.errors import ConfigError
from ageval.viewer import jobs, trials
from ageval.viewer.overlays import (
    declared_overlay_paths,
    list_overlay_files,
)
from ageval.viewer.overlays import (
    read_overlay_file as load_overlay_file,
)
from ageval.viewer.request import (
    JsonResponse,
    ViewerRequest,
    config_status,
    error_json,
    job_write_status,
    ok_json,
)


def retag_breadcrumbs(payload: dict[str, object], dataset_key: str) -> None:
    crumbs = payload.get("breadcrumb")
    if not isinstance(crumbs, list):
        return
    home = f"/jobs/{dataset_key}"
    prefix = "/jobs/"
    for crumb in crumbs:
        if not isinstance(crumb, dict):
            continue
        href = crumb.get("href")
        if href == "/":
            crumb["href"] = home
            continue
        if not isinstance(href, str) or not href.startswith(prefix):
            continue
        rest = href[len(prefix) :]
        if rest == dataset_key or rest.startswith(dataset_key + "/"):
            continue
        crumb["href"] = f"{home}/{rest}"


def list_jobs(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    try:
        if req.dataset_key() is None and not req.session.datasets:
            return ok_json(
                {
                    "ok": True,
                    "items": [],
                    "count": 0,
                    "total": 0,
                    "finished_count": 0,
                    "facets": {"kind": [], "source": [], "agent": [], "model": []},
                    "commands": {},
                }
            )
        opened = req.opened()
        payload = jobs.list_jobs(opened.root, async_sync=True, **req.jobs_list_query())
        payload["dataset_key"] = opened.key
        return ok_json(payload)
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def get_job(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        return ok_json(jobs.get_job(opened.root, params["job_id"], **req.task_page_query()))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def delete_preview(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        return ok_json(
            build_local_jobs_commands().preview_delete_job(opened.root, job_id=params["job_id"])
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def delete_job(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
    confirm = req.query_value("confirm")
    try:
        payload = build_local_jobs_commands().delete_job(
            opened.root,
            job_id=params["job_id"],
            confirm_token=confirm or None,
        )
    except ConfigError as exc:
        return error_json(job_write_status(exc), exc.error_code, str(exc))
    return ok_json(payload)


def list_overlays(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        overlay = jobs.job_overlay_mapping(opened.root, params["job_id"])
        prefixes = declared_overlay_paths(opened.root, overlay)
        return ok_json(list_overlay_files(opened.root, prefixes))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def read_overlay_file(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    q = trials.parse_query(req.query)
    try:
        opened = req.opened()
        overlay = jobs.job_overlay_mapping(opened.root, params["job_id"])
        prefixes = declared_overlay_paths(opened.root, overlay)
        rel = q.get("path") or ""
        if not rel:
            return error_json(400, "invalid_package", "path query required")
        return ok_json(load_overlay_file(opened.root, rel, prefixes))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def get_task(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    job_id = params["job_id"]
    task_id = params["task_id"]
    try:
        opened = req.opened()
        payload = trials.list_task_trials(opened.root, job_id, task_id)
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
    task = payload["task"]
    job = payload["job"]
    return ok_json(
        {
            "ok": True,
            "job": job,
            "task": task,
            "trials": payload["trials"],
            "agent_label": task.get("agent_label") or job.get("agent_label"),
            "model_label": task.get("model_label") or job.get("model_label"),
            "reasoning_effort": task.get("reasoning_effort") or job.get("reasoning_effort"),
            "provider_label": task.get("provider_label") or job.get("provider_label"),
            "dataset": task.get("dataset") or job.get("source"),
            "commands": payload.get("commands"),
            "run_command": payload.get("run_command"),
            "breadcrumb": [
                {"label": "Jobs", "href": f"/jobs/{opened.key}"},
                {"label": job_id, "href": f"/jobs/{opened.key}/{job_id}"},
                {"label": task_id, "href": None},
            ],
            "note": payload.get("note"),
        }
    )


def list_task_trials(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        payload = trials.list_task_trials(opened.root, params["job_id"], params["task_id"])
        retag_breadcrumbs(payload, opened.key)
        return ok_json(payload)
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def get_trial(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        payload = trials.get_trial(
            opened.root, params["job_id"], params["task_id"], params["run_id"]
        )
        retag_breadcrumbs(payload, opened.key)
        return ok_json(payload)
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_tree(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    q = trials.parse_query(req.query)
    try:
        opened = req.opened()
        return ok_json(
            trials.trial_tree(
                opened.root,
                params["job_id"],
                params["task_id"],
                params["run_id"],
                scope=q.get("scope", "root"),
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_file(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    q = trials.parse_query(req.query)
    try:
        opened = req.opened()
        rel = q.get("path") or ""
        if not rel:
            return error_json(400, "invalid_package", "path query required")
        return ok_json(
            trials.trial_file(
                opened.root, params["job_id"], params["task_id"], params["run_id"], relpath=rel
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_trajectory(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        return ok_json(
            trials.trial_trajectory(
                opened.root, params["job_id"], params["task_id"], params["run_id"]
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_observation(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        return ok_json(
            trials.trial_evaluation_observation(
                opened.root, params["job_id"], params["task_id"], params["run_id"]
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_checks(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.opened()
        return ok_json(
            trials.trial_evaluation_checks(
                opened.root, params["job_id"], params["task_id"], params["run_id"]
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def trial_package_file(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    q = trials.parse_query(req.query)
    try:
        opened = req.opened()
        rel = q.get("path") or ""
        if not rel:
            return error_json(400, "invalid_package", "path query required")
        return ok_json(
            trials.trial_package_file(
                opened.root, params["job_id"], params["task_id"], params["run_id"], relpath=rel
            )
        )
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
