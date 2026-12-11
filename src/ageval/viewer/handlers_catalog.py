"""Viewer HTTP handlers for plugin and agent catalog endpoints."""

from __future__ import annotations

from collections.abc import Mapping

from ageval.config.errors import ConfigError
from ageval.viewer import catalog
from ageval.viewer.request import JsonResponse, ViewerRequest, config_status, error_json, ok_json


def list_plugins(_req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return ok_json(catalog.list_plugins())


def list_agents(_req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return ok_json(catalog.list_agents())


def _catalog_call(req: ViewerRequest, *, kind: str, action: str) -> JsonResponse:
    source = req.query_value("source")
    package_id = req.query_value("id")
    version = req.query_value("version")
    if not source or not package_id or not version:
        return error_json(400, "invalid_package", "source, id, and version are required")
    try:
        if kind == "plugin" and action == "package":
            payload = catalog.plugin_package(source, package_id, version)
        elif kind == "plugin" and action == "tree":
            payload = catalog.plugin_tree(source, package_id, version)
        elif kind == "plugin" and action == "file":
            rel = req.query_value("path")
            if not rel:
                return error_json(400, "invalid_package", "path query required")
            payload = catalog.plugin_file(source, package_id, version, rel)
        elif kind == "agent" and action == "package":
            payload = catalog.agent_package(source, package_id, version)
        elif kind == "agent" and action == "tree":
            payload = catalog.agent_tree(source, package_id, version)
        elif kind == "agent" and action == "file":
            rel = req.query_value("path")
            if not rel:
                return error_json(400, "invalid_package", "path query required")
            payload = catalog.agent_file(source, package_id, version, rel)
        else:
            return error_json(404, "not_found", "unknown catalog API path")
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
    return ok_json(payload)


def plugin_package(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="plugin", action="package")


def plugin_tree(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="plugin", action="tree")


def plugin_file(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="plugin", action="file")


def agent_package(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="agent", action="package")


def agent_tree(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="agent", action="tree")


def agent_file(req: ViewerRequest, _params: Mapping[str, str]) -> JsonResponse:
    return _catalog_call(req, kind="agent", action="file")
