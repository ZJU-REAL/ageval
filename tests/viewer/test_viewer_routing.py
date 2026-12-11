"""Direct unit tests for Viewer declarative route dispatch and request parsing."""

from __future__ import annotations

from pathlib import Path

from ageval.viewer.request import ViewerRequest
from ageval.viewer.routing import ROUTES, dispatch_api
from ageval.viewer.session import open_view

REPO = Path(__file__).resolve().parents[2]
SUITE = REPO / "tests" / "fixtures" / "datasets" / "suite-min"


def _req(
    method: str,
    path: str,
    *,
    query: str = "",
    body: bytes = b"",
) -> ViewerRequest:
    return ViewerRequest(
        method=method,
        path=path,
        query=query,
        session=open_view(SUITE),
        content_length=len(body),
        read_body=lambda n: body[:n],
    )


def test_route_table_has_no_duplicate_method_segments() -> None:
    keys = [(route.method, route.segments) for route in ROUTES]
    assert len(keys) == len(set(keys))


def test_health_and_session_dispatch() -> None:
    health = dispatch_api(_req("GET", "/api/health"))
    assert health.status == 200
    assert health.payload == {"ok": True, "service": "ageval-viewer"}

    session = dispatch_api(_req("GET", "/api/session"))
    assert session.status == 200
    assert session.payload["ok"] is True


def test_trailing_slash_collection_prefixes_and_unknown_paths_404() -> None:
    empty_ds = dispatch_api(_req("GET", "/api/datasets/"))
    assert empty_ds.status == 404
    assert empty_ds.payload["message"] == "dataset key required"

    empty_job = dispatch_api(_req("GET", "/api/jobs/"))
    assert empty_job.status == 404
    assert empty_job.payload["message"] == "job id required"

    bad_ds = dispatch_api(_req("GET", "/api/datasets/suite-min/bogus"))
    assert bad_ds.status == 404
    assert bad_ds.payload["message"] == "unknown dataset API path"

    bad_job = dispatch_api(_req("GET", "/api/jobs/abc/bogus"))
    assert bad_job.status == 404
    assert bad_job.payload["message"] == "unknown jobs API path"

    bad_post = dispatch_api(_req("POST", "/api/jobs/abc/bogus"))
    assert bad_post.status == 404
    assert bad_post.payload["message"] == "unknown API path"


def test_share_create_rejects_bad_payloads() -> None:
    oversized = ViewerRequest(
        method="POST",
        path="/api/jobs/abc/share",
        query="",
        session=open_view(SUITE),
        content_length=70_000,
        read_body=lambda _n: b"",
    )
    resp = dispatch_api(oversized)
    assert resp.status == 400
    assert resp.payload["error"] == "invalid_request"

    bad_json = dispatch_api(_req("POST", "/api/jobs/abc/share", body=b"{not-json"))
    assert bad_json.status == 400
    assert bad_json.payload["message"] == "bad JSON"

    unknown_key = dispatch_api(_req("POST", "/api/jobs/abc/share", body=b'{"extra": 1}'))
    assert unknown_key.status == 400
    assert "unknown keys: extra" in str(unknown_key.payload["message"])

    bad_live = dispatch_api(_req("POST", "/api/jobs/abc/share", body=b'{"live": "yes"}'))
    assert bad_live.status == 400
    assert bad_live.payload["message"] == "live must be a boolean"


def test_catalog_requires_source_id_version() -> None:
    resp = dispatch_api(_req("GET", "/api/plugins/package", query="source=local&id=foo"))
    assert resp.status == 400
    assert resp.payload["error"] == "invalid_package"
