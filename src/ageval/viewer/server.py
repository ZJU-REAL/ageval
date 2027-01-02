"""Stdlib HTTP server for the local Dataset viewer SPA + Jobs JSON API."""

from __future__ import annotations

import errno
import json
import mimetypes
import sys
import threading
import webbrowser
from collections.abc import Mapping
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ageval.config.errors import ConfigError
from ageval.viewer.request import ViewerRequest
from ageval.viewer.routing import dispatch_api
from ageval.viewer.session import ViewSession, open_view

# Default bind: loopback only.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _bind_url(host: str, port: int) -> str:
    """Operator-facing bind URL (clickable in most terminals)."""
    # IPv6 literals need brackets in URLs.
    if ":" in host and not host.startswith("["):
        return f"http://[{host}]:{port}/"
    return f"http://{host}:{port}/"


def _raise_bind_error(host: str, port: int, exc: OSError) -> None:
    """Re-raise bind failures with a concrete URL (OS strerror often omits it)."""
    url = _bind_url(host, port)
    en = getattr(exc, "errno", None)
    if en in {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1)}:
        raise OSError(
            en,
            f"address already in use: {url} "
            f"(stop the other process or pass --port <free>; --port 0 = ephemeral)",
        ) from exc
    if en in {errno.EADDRNOTAVAIL, errno.EACCES, getattr(errno, "WSAEACCES", -1)}:
        raise OSError(
            en,
            f"cannot bind {url}: {exc.strerror or exc}",
        ) from exc
    raise OSError(
        en or 0,
        f"cannot bind {url}: {exc.strerror or exc}",
    ) from exc


def static_dir() -> Path:
    """Locate SPA under monorepo ``apps/viewer/dist`` (build artifact, gitignored).

    Package-adjacent ``static/`` is how installed wheels serve the SPA: the
    release build copies ``apps/viewer/dist`` there before ``uv build``.
    Run ``pnpm build`` in ``apps/viewer`` for local ``ageval view``.
    """
    env = Path(__file__).resolve()
    repo_dist = env.parents[3] / "apps" / "viewer" / "dist"
    pkg_data = env.parent / "static"
    for candidate in (repo_dist, pkg_data):
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    raise FileNotFoundError("viewer SPA not found (from apps/viewer: pnpm build → dist/)")


def _write_json(
    handler: BaseHTTPRequestHandler, status: int, payload: Mapping[str, object]
) -> None:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    if getattr(handler, "close_connection", False):
        handler.send_header("Connection", "close")
    cors = getattr(handler, "_cors", None)
    if callable(cors):
        cors()
    handler.end_headers()
    handler.wfile.write(body)


def _parse_content_length(headers: Message) -> int | None:
    """Parse ``Content-Length`` strictly as a non-negative integer, or ``None``."""
    values = headers.get_all("Content-Length") or []
    if not values:
        return 0
    if len(values) > 1:
        return None
    text = str(values[0]).strip()
    if not text:
        return 0
    if not text.isascii() or not text.isdigit():
        return None
    return int(text)


def normalize_open_path(raw: str | None) -> str:
    """Client route to open after start. Must be a same-origin path."""
    text = (raw or "/").strip() or "/"
    if not text.startswith("/"):
        text = f"/{text}"
    if text.startswith("//") or "://" in text or "\\" in text or "\n" in text:
        raise ConfigError(
            "invalid_package",
            f"invalid open path: {raw!r}",
            location="open",
        )
    return text


def make_handler(
    dataset_root: Path,
    assets: Path | None,
    *,
    session: ViewSession | None = None,
    cors_origin: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    bound = session if session is not None else open_view(dataset_root)
    assets_dir = assets.resolve(strict=False) if assets is not None else None

    class ViewerHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            sys.stderr.write(f"{self.address_string()} - {format % args}\n")

        def _cors(self) -> None:
            if not cors_origin:
                return
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            content_length = _parse_content_length(self.headers)
            if content_length is None:
                self.close_connection = True
                _write_json(
                    self,
                    400,
                    {"error": "invalid_request", "message": "invalid Content-Length header"},
                )
                return
            req = ViewerRequest(
                method=method,
                path=path,
                query=parsed.query,
                session=bound,
                content_length=content_length,
                read_body=self.rfile.read,
            )
            resp = dispatch_api(req)
            _write_json(self, resp.status, resp.payload)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path.startswith("/api/"):
                self._dispatch("GET")
                return
            if assets_dir is None:
                _write_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "service": "ageval-viewer",
                        "dev": True,
                        "message": "API only; open the Vite UI origin for the SPA",
                    },
                )
                return
            self._serve_spa(assets_dir, path)

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

        def _serve_spa(self, root: Path, path: str) -> None:
            rel = path.lstrip("/")
            if rel and ".." not in Path(rel).parts:
                candidate = (root / rel).resolve(strict=False)
                try:
                    candidate.relative_to(root)
                    if candidate.is_file():
                        mime, _ = mimetypes.guess_type(str(candidate))
                        self._serve_file(candidate, mime or "application/octet-stream")
                        return
                except ValueError:
                    pass
            self._serve_file(root / "index.html", "text/html; charset=utf-8")

        def _serve_file(self, path: Path, content_type: str) -> None:
            try:
                data = path.read_bytes()
            except OSError:
                _write_json(self, 404, {"error": "not_found", "message": "static asset missing"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

    return ViewerHandler


def serve_viewer(
    dataset_ref: str | Path,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    block: bool = True,
    dev: bool = False,
    open_path: str = "/",
    ui_port: int = 5173,
) -> dict[str, Any]:
    """Start the local viewer. Returns connection info.

    When *block* is True (CLI default), serve forever until KeyboardInterrupt.
    ``dev=True`` serves the JSON API only (no SPA bundle). Vite is the UI.
    The CLI tries to start ``pnpm --dir apps/viewer dev``; if that cannot run,
    it prints the two-process fallback instead of failing.
    """
    from ageval.viewer.dev_ui import (
        DEFAULT_UI_PORT,
        fallback_commands,
        stop_dev_ui,
        try_start_dev_ui,
    )

    session = open_view(dataset_ref)
    if len(session.datasets) == 1:
        only = session.datasets[0]
        dataset_id: str | None = only.dataset_id
        shown_root = str(only.root)
    else:
        dataset_id = None
        shown_root = str(session.parent) if session.parent is not None else ""
    route = normalize_open_path(open_path)
    ui_port_n = int(ui_port) if ui_port else DEFAULT_UI_PORT
    ui_origin = f"http://127.0.0.1:{ui_port_n}"
    assets = None if dev else static_dir()
    cors_origin = ui_origin if dev else None
    handler = make_handler(
        Path(shown_root or "."),
        assets,
        session=session,
        cors_origin=cors_origin,
    )
    try:
        server = ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        _raise_bind_error(host, port, exc)
        raise  # pragma: no cover — _raise_bind_error always raises
    # If port 0, OS assigns.
    actual_host, actual_port = server.server_address[:2]
    api_url = f"http://{actual_host}:{actual_port}/"
    api_origin = f"http://{actual_host}:{actual_port}"
    start_vite = bool(dev and block)
    ui = try_start_dev_ui(
        api_origin=api_origin,
        ui_port=ui_port_n,
        start=start_vite,
    )
    page_url = (
        f"{ui_origin}{route}"
        if dev and ui.started
        else f"http://{actual_host}:{actual_port}{route}"
    )
    info: dict[str, Any] = {
        "ok": True,
        "url": page_url,
        "api_url": api_url,
        "ui_url": page_url,
        "host": actual_host,
        "port": actual_port,
        "ui_port": ui_port_n if dev else actual_port,
        "dev": dev,
        "ui_started": ui.started,
        "ui_reason": ui.reason,
        "open_path": route,
        "dataset_id": dataset_id,
        "dataset_count": len(session.datasets),
        "landing": session.landing,
        "root": shown_root,
    }

    if open_browser and (not dev or ui.started):
        threading.Timer(0.4, lambda: webbrowser.open(page_url)).start()

    if block:
        if dev and ui.started:
            message = (
                "API + Vite listening; Ctrl+C stops both"
                if not ui.reused
                else "API listening; reused Vite already on ui_port"
            )
        elif dev:
            cmd_a, cmd_b = fallback_commands(api_origin=api_origin, ui_port=ui_port_n)
            message = f"API listening; Vite not started ({ui.reason})"
            sys.stderr.write(f"viewer: {message}\n  {cmd_a}\n  {cmd_b}\n")
            sys.stderr.flush()
            info["ui_commands"] = [cmd_a, cmd_b]
        else:
            message = "viewer listening; Ctrl+C to stop"
        payload = {
            "ok": True,
            "url": page_url,
            "api_url": api_url,
            "ui_url": page_url,
            "dev": dev,
            "ui_started": ui.started,
            "dataset_id": info["dataset_id"],
            "root": info["root"],
            "message": message,
        }
        if info.get("ui_commands"):
            payload["ui_commands"] = info["ui_commands"]
        print(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop_dev_ui(ui.proc)
            server.shutdown()
            server.server_close()
    else:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        info["server"] = server
        info["thread"] = thread

    return info
