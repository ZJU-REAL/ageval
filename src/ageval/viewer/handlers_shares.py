"""Viewer HTTP handlers for snapshot share status / create / revoke."""

from __future__ import annotations

import json
from collections.abc import Mapping

from ageval.config.errors import ConfigError
from ageval.viewer.request import (
    JsonResponse,
    ViewerRequest,
    config_status,
    error_json,
    ok_json,
    share_error_status,
)
from ageval.viewer.snapshot_share import (
    create_share,
    revoke_share,
)
from ageval.viewer.snapshot_share import (
    share_status as read_share_status,
)

_MAX_SHARE_BODY = 65_536


def _share_run_id(req: ViewerRequest) -> str | None:
    return req.query_value("run_id") or None


def _dispatch_share(
    req: ViewerRequest,
    *,
    action: str,
    job_id: str,
    run_id: str | None,
    live: bool = False,
) -> JsonResponse:
    try:
        opened = req.opened()
    except ConfigError as exc:
        return error_json(config_status(exc), exc.error_code, str(exc))
    try:
        if action == "status":
            payload = read_share_status(opened.root, job_id, run_id=run_id)
        elif action == "create":
            payload = create_share(opened.root, job_id, run_id=run_id, live=live)
        else:
            payload = revoke_share(opened.root, job_id, run_id=run_id)
    except ConfigError as exc:
        return error_json(share_error_status(exc), exc.error_code, str(exc))
    return ok_json(payload)


def share_status(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    return _dispatch_share(req, action="status", job_id=params["job_id"], run_id=_share_run_id(req))


def share_create(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    run_id = _share_run_id(req)
    length = req.content_length
    if length > _MAX_SHARE_BODY:
        return error_json(400, "invalid_request", "share request is too large")
    live = False
    if length:
        raw_bytes = req.read_body(length) if req.read_body is not None else b""
        try:
            body = json.loads(raw_bytes.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return error_json(400, "invalid_request", "bad JSON")
        if not isinstance(body, dict):
            return error_json(400, "invalid_request", "bad JSON")
        extra = set(body) - {"run_id", "live"}
        if extra:
            return error_json(
                400,
                "invalid_request",
                "unknown keys: " + ", ".join(sorted(str(k) for k in extra)),
            )
        posted = body.get("run_id")
        if isinstance(posted, str) and posted.strip():
            run_id = posted.strip()
        live_raw = body.get("live", False)
        if not isinstance(live_raw, bool):
            return error_json(400, "invalid_request", "live must be a boolean")
        live = live_raw
    return _dispatch_share(
        req,
        action="create",
        job_id=params["job_id"],
        run_id=run_id,
        live=live,
    )


def share_delete(req: ViewerRequest, params: Mapping[str, str]) -> JsonResponse:
    return _dispatch_share(req, action="revoke", job_id=params["job_id"], run_id=_share_run_id(req))
