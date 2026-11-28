from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlparse

from shelf_inspect.storage.sqlite_store import SqliteStore


def _load_dashboard() -> str:
    try:
        return files("shelf_inspect.api").joinpath("dashboard.html").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return "<!doctype html><h1>Shelf Inspection</h1><p>Dashboard asset is missing.</p>"


DASHBOARD_HTML = _load_dashboard()


class ApiServer:
    """Small authenticated read-only API used by the dashboard and probes."""

    def __init__(
        self,
        store: SqliteStore,
        host: str,
        port: int,
        token: str | None,
        status_provider: Callable[[], dict[str, Any]],
    ) -> None:
        if host not in {"127.0.0.1", "localhost", "::1"} and not token:
            raise ValueError("a non-loopback API bind requires SHELF_API_TOKEN")
        self.store = store
        self.host = host
        self.port = port
        self.token = token
        self.status_provider = status_provider
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _handler_factory(self) -> type[BaseHTTPRequestHandler]:
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "ShelfInspectAPI/0.1"

            def log_message(self, fmt: str, *args: object) -> None:
                return None

            def _authorized(self) -> bool:
                if api.token is None:
                    return True
                return self.headers.get("Authorization") == f"Bearer {api.token}"

            def _send_json(self, status: HTTPStatus, body: dict[str, Any]) -> None:
                encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(encoded)

            def _send_html(self, status: HTTPStatus, body: str) -> None:
                encoded = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; connect-src 'self'; "
                    "frame-ancestors 'none'",
                )
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                if url.path in {"/", "/dashboard"}:
                    self._send_html(HTTPStatus.OK, DASHBOARD_HTML)
                    return
                if url.path == "/healthz":
                    body = {"status": "ok", "store": api.store.health()}
                    self._send_json(HTTPStatus.OK, body)
                    return
                if not self._authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                    return
                if url.path == "/readyz":
                    body = api.status_provider()
                    code = HTTPStatus.OK if body.get("ready") else HTTPStatus.SERVICE_UNAVAILABLE
                    self._send_json(code, body)
                    return
                if url.path == "/api/v1/incidents":
                    query = parse_qs(url.query)
                    try:
                        limit = int(query.get("limit", ["50"])[0])
                    except ValueError:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid limit"})
                        return
                    if not 1 <= limit <= 500:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "limit out of range"})
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {"items": api.store.list_incidents(limit=limit)},
                    )
                    return
                if url.path == "/api/v1/summary":
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": api.status_provider(), "store": api.store.health()},
                    )
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        return Handler

    def start(self) -> None:
        if self._httpd is not None:
            return
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._handler_factory())
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="shelf-api",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def address(self) -> tuple[str, int]:
        if self._httpd is None:
            return self.host, self.port
        return self._httpd.server_address[:2]
