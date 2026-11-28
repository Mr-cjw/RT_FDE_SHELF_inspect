from __future__ import annotations

import hmac
import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlparse

from shelf_inspect.ops_agent.release import verify_manifest_signature

from .store import ControlPlaneStore

MAX_BODY_BYTES = 2 * 1024 * 1024


def _load_admin_html() -> str:
    try:
        return files("shelf_inspect.control_plane").joinpath("admin.html").read_text(
            encoding="utf-8"
        )
    except (FileNotFoundError, OSError):
        return "<!doctype html><h1>Shelf Control Plane</h1>"


ADMIN_HTML = _load_admin_html()


class ControlPlaneServer:
    def __init__(
        self,
        store: ControlPlaneStore,
        host: str,
        port: int,
        admin_token: str,
        release_public_key: str | None = None,
        require_signed_releases: bool = False,
        operator_token: str | None = None,
        viewer_token: str | None = None,
        extra_identities: dict[str, tuple[str, str] | tuple[str, str, str | None]] | None = None,
        required_approvals_default: int = 1,
        approval_group_default: str | None = None,
        approval_timeout_sec: int = 86400,
        session_ttl_sec: int = 8 * 3600,
        login_max_failures: int = 5,
        login_window_sec: int = 300,
    ) -> None:
        if not admin_token:
            raise ValueError("admin_token is required")
        if require_signed_releases and not release_public_key:
            raise ValueError("release_public_key is required when signed releases are mandatory")
        self.store = store
        self.host = host
        self.port = port
        self.admin_token = admin_token
        self.operator_token = operator_token
        self.viewer_token = viewer_token
        self.extra_identities: dict[str, tuple[str, str, str | None]] = {}
        for token, raw_identity in (extra_identities or {}).items():
            role, actor_id = raw_identity[0], raw_identity[1]
            group = raw_identity[2] if len(raw_identity) == 3 else None
            if not token or role not in {"admin", "operator", "viewer"} or not actor_id:
                raise ValueError("invalid named identity")
            self.extra_identities[token] = (role, actor_id, group)
        if not 1 <= required_approvals_default <= 10:
            raise ValueError("required_approvals_default must be between 1 and 10")
        if approval_timeout_sec <= 0:
            raise ValueError("approval_timeout_sec must be positive")
        if session_ttl_sec <= 0:
            raise ValueError("session_ttl_sec must be positive")
        if login_max_failures <= 0 or login_window_sec <= 0:
            raise ValueError("login throttle settings must be positive")
        self.session_ttl_sec = session_ttl_sec
        self.login_max_failures = login_max_failures
        self.login_window_sec = login_window_sec
        self._login_failures: dict[str, list[float]] = {}
        self._login_lock = threading.Lock()
        self.required_approvals_default = required_approvals_default
        self.approval_group_default = approval_group_default or None
        self.approval_timeout_sec = approval_timeout_sec
        self.release_public_key = release_public_key
        self.require_signed_releases = require_signed_releases
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _handler_factory(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "ShelfControlPlane/0.1"

            def log_message(self, fmt: str, *args: object) -> None:
                return None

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

            def _bearer_token(self) -> str | None:
                header = self.headers.get("Authorization", "")
                if not header.startswith("Bearer "):
                    return None
                return header[7:].strip() or None

            def _identity_for_token(self) -> dict[str, str] | None:
                token = self._bearer_token()
                if not token:
                    return None
                if hmac.compare_digest(token, server.admin_token):
                    return {
                        "role": "admin",
                        "actor_id": "admin",
                        "group": server.approval_group_default or "",
                    }
                if server.operator_token and hmac.compare_digest(token, server.operator_token):
                    return {
                        "role": "operator",
                        "actor_id": "operator",
                        "group": server.approval_group_default or "",
                    }
                if server.viewer_token and hmac.compare_digest(token, server.viewer_token):
                    return {"role": "viewer", "actor_id": "viewer", "group": ""}
                identity = server.extra_identities.get(token)
                if identity is not None:
                    role, actor_id, group = identity
                    return {
                        "role": role,
                        "actor_id": actor_id,
                        "group": group or "",
                        "auth_type": "env_token",
                    }
                session_identity = server.store.authenticate_session(token)
                if session_identity is not None:
                    return session_identity
                return None

            def _login_allowed(self) -> bool:
                remote = self._remote()
                now = time.monotonic()
                with server._login_lock:
                    failures = [
                        stamp
                        for stamp in server._login_failures.get(remote, [])
                        if now - stamp <= server.login_window_sec
                    ]
                    if failures:
                        server._login_failures[remote] = failures
                    else:
                        server._login_failures.pop(remote, None)
                    return len(failures) < server.login_max_failures

            def _record_login_failure(self) -> None:
                remote = self._remote()
                with server._login_lock:
                    server._login_failures.setdefault(remote, []).append(time.monotonic())

            def _authorized_device(self) -> dict[str, Any] | None:
                token = self._bearer_token()
                if token is None:
                    return None
                return server.store.authenticate_device(token)

            def _read_json(self) -> dict[str, Any]:
                raw_length = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_length)
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if length <= 0 or length > MAX_BODY_BYTES:
                    raise ValueError("request body is empty or too large")
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ValueError("request body must be JSON") from exc
                if not isinstance(body, dict):
                    raise ValueError("request body must be a JSON object")
                return body

            def _remote(self) -> str:
                return str(self.client_address[0])

            def do_GET(self) -> None:  # noqa: N802
                try:
                    url = urlparse(self.path)
                    if url.path in {"/", "/admin"}:
                        self._send_html(HTTPStatus.OK, ADMIN_HTML)
                        return
                    if url.path == "/healthz":
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "store": server.store.health()},
                        )
                        return
                    if url.path == "/api/v1/auth/me":
                        identity = self._identity_for_token()
                        if identity is None:
                            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                            return
                        self._send_json(HTTPStatus.OK, {"identity": identity})
                        return
                    if url.path.startswith("/api/v1/admin/"):
                        identity = self._identity_for_token()
                        if identity is None:
                            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                            return
                        self._admin_get(url.path, parse_qs(url.query))
                        return
                    if url.path == "/api/v1/device/update":
                        device = self._authorized_device()
                        if device is None:
                            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                            return
                        self._send_json(
                            HTTPStatus.OK,
                            {"device": device, "update": server.store.get_update(device)},
                        )
                        return
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                except PermissionError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error"})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    url = urlparse(self.path)
                    if url.path == "/api/v1/auth/login":
                        if not self._login_allowed():
                            self._send_json(
                                HTTPStatus.TOO_MANY_REQUESTS,
                                {"error": "login_rate_limited"},
                            )
                            return
                        body = self._read_json()
                        username = str(body.get("username", ""))
                        password = str(body.get("password", ""))
                        user = server.store.authenticate_user(username, password)
                        if user is None:
                            self._record_login_failure()
                            server.store.record_audit(
                                "auth",
                                username or "unknown",
                                "login_failed",
                                "session",
                                username or "unknown",
                                remote_addr=self._remote(),
                            )
                            self._send_json(
                                HTTPStatus.UNAUTHORIZED,
                                {"error": "invalid_credentials"},
                            )
                            return
                        session_token, user, expires_at_ms = server.store.create_session(
                            username=username,
                            ttl_sec=server.session_ttl_sec,
                            remote_addr=self._remote(),
                        )
                        with server._login_lock:
                            server._login_failures.pop(self._remote(), None)
                        server.store.record_audit(
                            "user",
                            username,
                            "login_succeeded",
                            "session",
                            username,
                            remote_addr=self._remote(),
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "session_token": session_token,
                                "expires_at_ms": expires_at_ms,
                                "user": user,
                            },
                        )
                        return
                    if url.path == "/api/v1/auth/logout":
                        token = self._bearer_token()
                        if not token or not server.store.revoke_session(token):
                            self._send_json(
                                HTTPStatus.UNAUTHORIZED,
                                {"error": "session_required"},
                            )
                            return
                        self._send_json(HTTPStatus.OK, {"logged_out": True})
                        return
                    if url.path == "/api/v1/device/heartbeat":
                        device = self._authorized_device()
                        if device is None:
                            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                            return
                        body = self._read_json()
                        updated = server.store.heartbeat(
                            device_id=device["device_id"],
                            current_version=(
                                str(body["current_version"])
                                if body.get("current_version") is not None
                                else None
                            ),
                            health=body.get("health") if isinstance(body.get("health"), dict) else None,
                            remote_addr=self._remote(),
                        )
                        updated["last_health"] = updated.get("last_health")
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "device": updated,
                                "update": server.store.get_update(updated),
                            },
                        )
                        return
                    if not url.path.startswith("/api/v1/admin/"):
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    identity = self._identity_for_token()
                    if identity is None:
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                        return
                    self._admin_post(url.path, identity)
                except KeyError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"missing field: {exc.args[0]}"},
                    )
                except PermissionError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error"})

            def _admin_get(self, path: str, query: dict[str, list[str]]) -> None:
                if path == "/api/v1/admin/devices":
                    self._send_json(HTTPStatus.OK, {"items": server.store.list_devices()})
                    return
                if path == "/api/v1/admin/releases":
                    self._send_json(HTTPStatus.OK, {"items": server.store.list_releases()})
                    return
                if path == "/api/v1/admin/rollouts":
                    self._send_json(HTTPStatus.OK, {"items": server.store.list_rollouts()})
                    return
                if path == "/api/v1/admin/audit":
                    try:
                        limit = int(query.get("limit", ["100"])[0])
                    except ValueError as exc:
                        raise ValueError("invalid audit limit") from exc
                    if not 1 <= limit <= 500:
                        raise ValueError("audit limit out of range")
                    self._send_json(
                        HTTPStatus.OK,
                        {"items": server.store.list_audit(limit=limit)},
                    )
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def _admin_post(self, path: str, identity: dict[str, str]) -> None:
                role = identity["role"]
                actor_id = identity["actor_id"]
                if role not in {"admin", "operator"}:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "operator_role_required"})
                    return
                if path.startswith("/api/v1/admin/releases/") and path.endswith("/withdraw"):
                    version = path.removeprefix("/api/v1/admin/releases/").removesuffix(
                        "/withdraw"
                    )
                    if not version:
                        raise ValueError("release version is required")
                    release = server.store.withdraw_release(
                        version,
                        actor_id=actor_id,
                        allow_any=role == "admin",
                        remote_addr=self._remote(),
                    )
                    self._send_json(HTTPStatus.OK, {"release": release})
                    return
                if path.startswith("/api/v1/admin/releases/") and (
                    path.endswith("/approve") or path.endswith("/reject")
                ):
                    if role != "admin":
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "admin_role_required"})
                        return
                    action = path.rsplit("/", 1)[-1]
                    version = (
                        path.removeprefix("/api/v1/admin/releases/")
                        .removesuffix(f"/{action}")
                    )
                    if not version:
                        raise ValueError("release version is required")
                    release_info = server.store.get_release(version)
                    if release_info is None:
                        raise ValueError(f"unknown release: {version}")
                    if (
                        release_info["approval_group"]
                        and identity["group"] != release_info["approval_group"]
                    ):
                        self._send_json(
                            HTTPStatus.FORBIDDEN,
                            {"error": "approval_group_mismatch"},
                        )
                        return
                    body = self._read_json()
                    note = body.get("note")
                    if action == "approve":
                        release = server.store.approve_release(
                            version,
                            actor_id=actor_id,
                            actor_group=identity["group"],
                            note=str(note) if note is not None else None,
                            remote_addr=self._remote(),
                        )
                    else:
                        release = server.store.reject_release(
                            version,
                            actor_id=actor_id,
                            actor_group=identity["group"],
                            note=str(note) if note is not None else None,
                            remote_addr=self._remote(),
                        )
                    self._send_json(HTTPStatus.OK, {"release": release})
                    return
                if path == "/api/v1/admin/devices":
                    body = self._read_json()
                    token, device = server.store.register_device(
                        device_id=str(body["device_id"]),
                        site_id=str(body["site_id"]),
                        name=str(body.get("name", body["device_id"])),
                        ring=str(body.get("ring", "pilot")),
                        remote_addr=self._remote(),
                        actor_id=actor_id,
                    )
                    self._send_json(
                        HTTPStatus.CREATED,
                        {
                            "device": device,
                            "device_token": token,
                            "warning": "device_token is shown once and must be stored securely",
                        },
                    )
                    return
                if path.startswith("/api/v1/admin/devices/") and path.endswith("/revoke"):
                    device_id = path.removeprefix("/api/v1/admin/devices/").removesuffix("/revoke")
                    if not device_id:
                        raise ValueError("device_id is required")
                    if not server.store.revoke_device(
                        device_id,
                        remote_addr=self._remote(),
                        actor_id=actor_id,
                    ):
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    self._send_json(HTTPStatus.OK, {"revoked": device_id})
                    return
                if path == "/api/v1/admin/releases":
                    body = self._read_json()
                    manifest = body.get("manifest")
                    if not isinstance(manifest, dict):
                        raise ValueError("manifest must be a JSON object")
                    version = str(body.get("version") or manifest.get("version") or "")
                    download_url = str(body.get("download_url") or "")
                    parsed = urlparse(download_url)
                    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                        raise ValueError("download_url must be an http(s) URL")
                    signature_verified = False
                    if server.release_public_key:
                        try:
                            verify_manifest_signature(manifest, server.release_public_key)
                            signature_verified = True
                        except Exception as exc:
                            raise ValueError(f"release signature verification failed: {exc}") from exc
                    elif server.require_signed_releases:
                        raise ValueError("signed release is required")
                    required_approvals = (
                        int(body.get("required_approvals", 1))
                        if role == "admin"
                        else server.required_approvals_default
                    )
                    approval_group = (
                        str(body.get("approval_group") or server.approval_group_default or "")
                        or None
                    )
                    approval_deadline_ms = (
                        int(time.time() * 1000) + server.approval_timeout_sec * 1000
                        if role != "admin"
                        else None
                    )
                    release = server.store.add_release(
                        version=version,
                        manifest=manifest,
                        download_url=download_url,
                        signature_verified=signature_verified,
                        remote_addr=self._remote(),
                        actor_id=actor_id,
                        state=("approved" if role == "admin" else "pending_approval"),
                        required_approvals=required_approvals,
                        approval_group=approval_group,
                        approval_deadline_ms=approval_deadline_ms,
                    )
                    self._send_json(HTTPStatus.CREATED, {"release": release})
                    return
                if path == "/api/v1/admin/rollouts":
                    body = self._read_json()
                    rings = body.get("rings")
                    if not isinstance(rings, list):
                        raise ValueError("rings must be a list")
                    percentage = int(body.get("percentage", 100))
                    rollout = server.store.create_rollout(
                        release_version=str(body["release_version"]),
                        rings=[str(ring) for ring in rings],
                        percentage=percentage,
                        remote_addr=self._remote(),
                        actor_id=actor_id,
                    )
                    self._send_json(HTTPStatus.CREATED, {"rollout": rollout})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        return Handler

    def start(self) -> None:
        if self._httpd is not None:
            return
        self.store.prune_sessions()
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._handler_factory())
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="shelf-control-plane",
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
