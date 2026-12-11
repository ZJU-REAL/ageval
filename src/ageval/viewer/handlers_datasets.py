"""Viewer HTTP handlers for health, session, and dataset endpoints."""

from __future__ import annotations

from collections.abc import Mapping

from ageval.config.errors import ConfigError
from ageval.viewer import catalog
from ageval.viewer.request import JsonResponse, ViewerRequest, config_status, error_json, ok_json


def health(_req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return ok_json({"ok": True, "service": "ageval-viewer"})


def session_info(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return ok_json(req.session.as_dict())


def list_datasets(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return ok_json({"ok": True, "items": [item.as_dict() for item in req.session.datasets]})


def dataset_package(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.session.by_key(params["key"])
        return ok_json(catalog.dataset_package(opened))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def dataset_tree(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    try:
        opened = req.session.by_key(params["key"])
        return ok_json(catalog.dataset_tree(opened))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))


def dataset_file(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    rel = req.query_value("path")
    try:
        opened = req.session.by_key(params["key"])
        if not rel:
            return error_json(400, "invalid_package", "path query required")
        return ok_json(catalog.dataset_file(opened, rel))
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
