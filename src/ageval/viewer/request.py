"""HTTP request/response primitives and query helpers for the local Viewer API."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypedDict
from urllib.parse import parse_qs

from ageval.config.errors import ConfigError
from ageval.viewer.session import OpenedDataset, ViewSession

_WRITE_CONFLICT = frozenset({"job_in_progress", "job_claimed_elsewhere", "job_inner_attempt"})


class JobsListParams(TypedDict, total=False):
    include_chart_refs: bool
    include_facets: bool
    page: int
    page_size: int
    kind: str | None
    source: str | None
    agent: str | None
    model: str | None
    q: str | None
    sort: str | None
    direction: str | None


class TaskPageParams(TypedDict, total=False):
    page: int
    page_size: int
    reason: str
    sort: str | None
    direction: str | None


@dataclass(frozen=True, slots=True)
class JsonResponse:
    """Structured JSON HTTP response returned by Viewer route handlers."""

    status: int
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class ViewerRequest:
    """Parsed HTTP request passed to Viewer API handlers."""

    method: str
    path: str
    query: str
    session: ViewSession
    content_length: int = 0
    read_body: Callable[[int], bytes] | None = None

    def query_value(self, name: str) -> str:
        return (parse_qs(self.query).get(name) or [""])[0].strip()

    def dataset_key(self) -> str | None:
        return self.query_value("dataset") or None

    def opened(self) -> OpenedDataset:
        return self.session.by_key(self.dataset_key())

    def jobs_list_query(self) -> JobsListParams:
        """Query options for ``GET /api/jobs`` (filters, sort, pagination, chart_refs)."""
        parsed = parse_qs(self.query)
        raw_includes = parsed.get("include") or []
        tokens = {
            part.strip().lower()
            for item in raw_includes
            for part in item.split(",")
            if part.strip()
        }
        out: JobsListParams = {"include_facets": True}
        if "chart_refs" in tokens:
            out["include_chart_refs"] = True
        if "page" in parsed:
            raw_page = (parsed.get("page") or [""])[0].strip()
            try:
                out["page"] = int(raw_page)
            except ValueError:
                out["page"] = 1
            raw_size = (parsed.get("page_size") or [""])[0].strip()
            try:
                out["page_size"] = int(raw_size) if raw_size else 50
            except ValueError:
                out["page_size"] = 50
        if kind := (parsed.get("kind") or [""])[0].strip():
            out["kind"] = kind
        if source := (parsed.get("source") or [""])[0].strip():
            out["source"] = source
        if agent := (parsed.get("agent") or [""])[0].strip():
            out["agent"] = agent
        if model := (parsed.get("model") or [""])[0].strip():
            out["model"] = model
        if q := (parsed.get("q") or [""])[0].strip():
            out["q"] = q
        if sort := (parsed.get("sort") or [""])[0].strip():
            out["sort"] = sort
        if direction := (parsed.get("dir") or [""])[0].strip():
            out["direction"] = direction
        return out

    def task_page_query(self) -> TaskPageParams:
        """Page the suite task table. Absent ``page`` keeps the full task list."""
        parsed = parse_qs(self.query)
        if "page" not in parsed:
            return {}
        raw_page = (parsed.get("page") or [""])[0].strip()
        try:
            page = int(raw_page)
        except ValueError:
            page = 1
        raw_size = (parsed.get("page_size") or [""])[0].strip()
        try:
            page_size = int(raw_size) if raw_size else 50
        except ValueError:
            page_size = 50
        sort = (parsed.get("sort") or [""])[0].strip()
        direction = (parsed.get("dir") or [""])[0].strip()
        return {
            "page": page,
            "page_size": page_size,
            "reason": (parsed.get("reason") or [""])[0],
            "sort": sort or None,
            "direction": direction or None,
        }


RouteHandler = Callable[[ViewerRequest, Mapping[str, str]], JsonResponse]


def ok_json(payload: Mapping[str, object], status: int = 200) -> JsonResponse:
    return JsonResponse(status=status, payload=payload)


def error_json(status: int, code: str, message: str) -> JsonResponse:
    return JsonResponse(status=status, payload={"error": code, "message": message})


def config_status(exc: ConfigError) -> int:
    if "unknown" in exc.error_code:
        return 404
    return 400


def job_write_status(exc: ConfigError) -> int:
    if exc.error_code == "unknown_task":
        return 404
    if exc.error_code in _WRITE_CONFLICT:
        return 409
    return 400


def share_error_status(exc: ConfigError) -> int:
    if exc.error_code == "unauthorized":
        return 401
    if exc.error_code == "not_found":
        return 404
    return config_status(exc)
