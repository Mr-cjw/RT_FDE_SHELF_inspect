from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from shelf_inspect.control_plane.client import ControlPlaneClient
from shelf_inspect.control_plane.server import ControlPlaneServer
from shelf_inspect.control_plane.store import ControlPlaneStore


def _signed_manifest(bundle: Path, private_key: Path) -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from shelf_inspect.ops_agent.release import build_signed_manifest

    key = Ed25519PrivateKey.generate()
    private_key.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_key = private_key.with_name("public.pem")
    public_key.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    (bundle / "config.json").write_text("{}", encoding="utf-8")
    path = build_signed_manifest(bundle, "0.2.0", private_key)
    return json.loads(path.read_text(encoding="utf-8")), public_key


def _request(
    method: str,
    url: str,
    token: str,
    body: dict | None = None,
) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return response.status, json.loads(response.read())


def test_control_plane_registration_release_rollout_and_audit(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    manifest, public_key = _signed_manifest(bundle, tmp_path / "private.pem")
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store=store,
        host="127.0.0.1",
        port=0,
        admin_token="admin-secret",
        release_public_key=str(public_key),
        require_signed_releases=True,
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        status, registered = _request(
            "POST",
            f"{base}/api/v1/admin/devices",
            "admin-secret",
            {"device_id": "edge-001", "site_id": "store-001", "name": "Edge 1", "ring": "pilot"},
        )
        assert status == 201
        device_token = registered["device_token"]
        assert store.get_device("edge-001")["state"] == "active"
        database = tmp_path / "control.sqlite3"
        wal = tmp_path / "control.sqlite3-wal"
        raw_database = database.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
        assert device_token.encode("utf-8") not in raw_database

        status, _ = _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "admin-secret",
            {
                "version": "0.2.0",
                "manifest": manifest,
                "download_url": "http://127.0.0.1:9000/release.tar.gz",
            },
        )
        assert status == 201
        status, rollout = _request(
            "POST",
            f"{base}/api/v1/admin/rollouts",
            "admin-secret",
            {"release_version": "0.2.0", "rings": ["pilot"]},
        )
        assert status == 201
        assert rollout["rollout"]["state"] == "active"
        assert rollout["rollout"]["percentage"] == 100
        status, rollouts = _request("GET", f"{base}/api/v1/admin/rollouts", "admin-secret")
        assert status == 200
        assert rollouts["items"][0]["percentage"] == 100

        client = ControlPlaneClient(base, device_token)
        update = client.check_update(
            "0.1.0",
            {"ready": True, "frames": 10},
        )
        assert update["update"]["release_version"] == "0.2.0"
        assert update["device"]["last_health"]["ready"] is True

        status, audit = _request("GET", f"{base}/api/v1/admin/audit?limit=20", "admin-secret")
        assert status == 200
        actions = {item["action"] for item in audit["items"]}
        assert {"device_registered", "release_published", "rollout_created"} <= actions

        status, _ = _request(
            "POST",
            f"{base}/api/v1/admin/devices/edge-001/revoke",
            "admin-secret",
        )
        assert status == 200
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request("GET", f"{base}/api/v1/device/update", device_token)
        assert exc.value.code == 401
    finally:
        server.stop()
        store.close()


def test_control_plane_requires_admin_auth(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(store, "127.0.0.1", 0, "admin-secret")
    try:
        server.start()
        host, port = server.address
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request("GET", f"http://{host}:{port}/api/v1/admin/devices", "wrong")
        assert exc.value.code == 401
    finally:
        server.stop()
        store.close()


def test_device_token_rotation_invalidates_previous_token(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    try:
        first, _ = store.register_device("edge-002", "store-002", "Edge 2", "pilot")
        second, _ = store.register_device("edge-002", "store-002", "Edge 2", "pilot")
        assert store.authenticate_device(first) is None
        assert store.authenticate_device(second) is not None
    finally:
        store.close()


def test_control_plane_can_require_signed_releases(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    try:
        with pytest.raises(ValueError, match="release_public_key"):
            ControlPlaneServer(
                store,
                "127.0.0.1",
                0,
                "admin-secret",
                require_signed_releases=True,
            )
    finally:
        store.close()


def test_rollout_percentage_can_hold_back_devices(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    try:
        store.register_device("edge-003", "store-003", "Edge 3", "pilot")
        store.add_release(
            "2.0.0",
            {"version": "2.0.0", "files": {}},
            "http://example.invalid/release.tar.gz",
            False,
        )
        store.create_rollout("2.0.0", ["pilot"], percentage=0)
        device = store.get_device("edge-003") or {}
        device["current_version"] = "1.0.0"
        assert store.get_update(device) is None
        store.create_rollout("2.0.0", ["pilot"], percentage=100)
        assert store.get_update(device)["release_version"] == "2.0.0"
    finally:
        store.close()


def test_control_plane_dashboard_and_roles(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        operator_token="operator-secret",
        viewer_token="viewer-secret",
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        with urllib.request.urlopen(f"{base}/", timeout=3) as response:
            html = response.read().decode("utf-8")
        assert "Shelf Control Plane" in html
        assert "注册设备" in html
        assert "提交 Release" in html
        assert "创建 Rollout" in html

        status, devices = _request(
            "GET",
            f"{base}/api/v1/admin/devices",
            "viewer-secret",
        )
        assert status == 200
        assert devices == {"items": []}

        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/admin/devices",
                "viewer-secret",
                {"device_id": "viewer-device", "site_id": "store"},
            )
        assert exc.value.code == 403

        status, registered = _request(
            "POST",
            f"{base}/api/v1/admin/devices",
            "operator-secret",
            {"device_id": "operator-device", "site_id": "store", "ring": "pilot"},
        )
        assert status == 201
        assert registered["device_token"]

        status, submitted = _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "operator-secret",
            {
                "version": "1.0.0",
                "manifest": {"version": "1.0.0"},
                "download_url": "https://example.invalid/1.0.0.tar.gz",
            },
        )
        assert status == 201
        assert submitted["release"]["state"] == "pending_approval"

        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/admin/rollouts",
                "operator-secret",
                {"release_version": "1.0.0", "rings": ["pilot"]},
            )
        assert exc.value.code == 400

        status, approved = _request(
            "POST",
            f"{base}/api/v1/admin/releases/1.0.0/approve",
            "admin-secret",
            {"note": "pilot approved"},
        )
        assert status == 200
        assert approved["release"]["state"] == "approved"

        status, rollout = _request(
            "POST",
            f"{base}/api/v1/admin/rollouts",
            "operator-secret",
            {"release_version": "1.0.0", "rings": ["pilot"], "percentage": 100},
        )
        assert status == 201
        assert rollout["rollout"]["state"] == "active"

        status, audit = _request(
            "GET",
            f"{base}/api/v1/admin/audit?limit=20",
            "viewer-secret",
        )
        assert status == 200
        actions = {item["action"] for item in audit["items"]}
        assert {"device_registered", "release_submitted", "release_approved", "rollout_created"} <= actions
        assert {"operator", "admin"} <= {item["actor_id"] for item in audit["items"]}
    finally:
        server.stop()
        store.close()


def test_operator_release_requires_admin_approval_and_can_be_rejected(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        operator_token="operator-secret",
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        status, submitted = _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "operator-secret",
            {
                "version": "2.0.0",
                "manifest": {"version": "2.0.0"},
                "download_url": "https://example.invalid/2.0.0.tar.gz",
            },
        )
        assert status == 201
        assert submitted["release"]["state"] == "pending_approval"
        status, rejected = _request(
            "POST",
            f"{base}/api/v1/admin/releases/2.0.0/reject",
            "admin-secret",
            {"note": "validation failed"},
        )
        assert status == 200
        assert rejected["release"]["state"] == "rejected"
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/admin/rollouts",
                "operator-secret",
                {"release_version": "2.0.0", "rings": ["pilot"]},
            )
        assert exc.value.code == 400
        status, audit = _request(
            "GET", f"{base}/api/v1/admin/audit?limit=20", "admin-secret"
        )
        assert status == 200
        assert "release_rejected" in {item["action"] for item in audit["items"]}
    finally:
        server.stop()
        store.close()


def test_control_plane_schema_v2_release_is_migrated_to_approved(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old-control.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE control_schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO control_schema_meta(key, value) VALUES ('schema_version', '2');
        CREATE TABLE releases (
            version TEXT PRIMARY KEY,
            manifest_json TEXT NOT NULL,
            download_url TEXT NOT NULL,
            signature_verified INTEGER NOT NULL,
            published_at_ms INTEGER NOT NULL
        );
        INSERT INTO releases VALUES ('1.0.0', '{"version":"1.0.0"}', 'https://example/1.tar.gz', 1, 1000);
        CREATE TABLE rollouts (
            rollout_id TEXT PRIMARY KEY,
            release_version TEXT NOT NULL,
            rings_json TEXT NOT NULL,
            state TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        );
        """
    )
    connection.close()
    store = ControlPlaneStore(path)
    try:
        release = store.get_release("1.0.0")
        assert release is not None
        assert release["state"] == "approved"
        version = store._connection.execute(
            "SELECT value FROM control_schema_meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        assert version == "6"
        assert release["required_approvals"] == 1
        assert release["approvals"] == []
    finally:
        store.close()


def test_named_admin_dual_approval_requires_two_distinct_admins(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        extra_identities={
            "admin-a-token": ("admin", "admin-a"),
            "admin-b-token": ("admin", "admin-b"),
            "operator-a-token": ("operator", "operator-a"),
        },
        required_approvals_default=2,
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        status, submitted = _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "operator-a-token",
            {
                "version": "3.0.0",
                "manifest": {"version": "3.0.0"},
                "download_url": "https://example.invalid/3.0.0.tar.gz",
            },
        )
        assert status == 201
        assert submitted["release"]["state"] == "pending_approval"
        assert submitted["release"]["required_approvals"] == 2

        status, first = _request(
            "POST",
            f"{base}/api/v1/admin/releases/3.0.0/approve",
            "admin-a-token",
            {"note": "first approval"},
        )
        assert status == 200
        assert first["release"]["state"] == "pending_approval"
        assert len(first["release"]["approvals"]) == 1

        status, repeated = _request(
            "POST",
            f"{base}/api/v1/admin/releases/3.0.0/approve",
            "admin-a-token",
            {"note": "duplicate"},
        )
        assert status == 200
        assert repeated["release"]["state"] == "pending_approval"
        assert len(repeated["release"]["approvals"]) == 1

        status, second = _request(
            "POST",
            f"{base}/api/v1/admin/releases/3.0.0/approve",
            "admin-b-token",
            {"note": "second approval"},
        )
        assert status == 200
        assert second["release"]["state"] == "approved"
        assert len(second["release"]["approvals"]) == 2

        status, rollout = _request(
            "POST",
            f"{base}/api/v1/admin/rollouts",
            "operator-a-token",
            {"release_version": "3.0.0", "rings": ["pilot"], "percentage": 100},
        )
        assert status == 201
        assert rollout["rollout"]["state"] == "active"
    finally:
        server.stop()
        store.close()


def test_approval_group_restricts_admins(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        extra_identities={
            "alice-token": ("admin", "alice", "platform"),
            "bob-token": ("admin", "bob", "platform"),
            "charlie-token": ("admin", "charlie", "other"),
            "operator-token": ("operator", "operator-a", "platform"),
        },
        required_approvals_default=2,
        approval_group_default="platform",
        approval_timeout_sec=3600,
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        status, submitted = _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "operator-token",
            {
                "version": "5.0.0",
                "manifest": {"version": "5.0.0"},
                "download_url": "https://example.invalid/5.0.0.tar.gz",
            },
        )
        assert status == 201
        assert submitted["release"]["approval_group"] == "platform"
        assert submitted["release"]["approval_deadline_ms"]

        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/admin/releases/5.0.0/approve",
                "charlie-token",
                {"note": "wrong group"},
            )
        assert exc.value.code == 403

        status, first = _request(
            "POST",
            f"{base}/api/v1/admin/releases/5.0.0/approve",
            "alice-token",
            {"note": "alice"},
        )
        assert status == 200
        assert first["release"]["state"] == "pending_approval"
        status, second = _request(
            "POST",
            f"{base}/api/v1/admin/releases/5.0.0/approve",
            "bob-token",
            {"note": "bob"},
        )
        assert status == 200
        assert second["release"]["state"] == "approved"
        assert second["release"]["approvals"][0]["approver_group"] == "platform"
    finally:
        server.stop()
        store.close()


def test_submitter_can_withdraw_pending_release(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        extra_identities={
            "operator-a": ("operator", "operator-a", None),
            "operator-b": ("operator", "operator-b", None),
        },
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "operator-a",
            {
                "version": "6.0.0",
                "manifest": {"version": "6.0.0"},
                "download_url": "https://example.invalid/6.0.0.tar.gz",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/admin/releases/6.0.0/withdraw",
                "operator-b",
                {},
            )
        assert exc.value.code == 403
        status, withdrawn = _request(
            "POST",
            f"{base}/api/v1/admin/releases/6.0.0/withdraw",
            "operator-a",
            {},
        )
        assert status == 200
        assert withdrawn["release"]["state"] == "withdrawn"
    finally:
        server.stop()
        store.close()


def test_approval_deadline_expires_pending_release(tmp_path: Path) -> None:
    import time

    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    try:
        store.add_release(
            "7.0.0",
            {"version": "7.0.0"},
            "https://example.invalid/7.0.0.tar.gz",
            False,
            state="pending_approval",
            required_approvals=1,
            approval_deadline_ms=int(time.time() * 1000) - 1,
        )
        with pytest.raises(ValueError, match="deadline"):
            store.approve_release("7.0.0", actor_id="admin-a")
        assert store.get_release("7.0.0")["state"] == "expired"
    finally:
        store.close()


def test_named_identity_parser_supports_approval_group() -> None:
    from shelf_inspect.control_plane.cli import _parse_named_identities

    identities = _parse_named_identities("alice@platform:token-a,bob:token-b", "admin")
    assert identities["token-a"] == ("admin", "alice", "platform")
    assert identities["token-b"] == ("admin", "bob", None)


def test_local_user_password_and_session_lifecycle(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    try:
        user = store.create_user("alice", "correct-horse-battery", "admin", "platform")
        assert user["role"] == "admin"
        assert user["group"] == "platform"
        raw = (tmp_path / "control.sqlite3").read_bytes()
        wal = tmp_path / "control.sqlite3-wal"
        raw += wal.read_bytes() if wal.exists() else b""
        assert b"correct-horse-battery" not in raw
        assert store.authenticate_user("alice", "wrong-password") is None
        assert store.authenticate_user("alice", "correct-horse-battery")["username"] == "alice"
        token, _, expires_at_ms = store.create_session("alice", ttl_sec=60)
        identity = store.authenticate_session(token)
        assert identity["role"] == "admin"
        assert identity["group"] == "platform"
        assert expires_at_ms > 0
        assert store.revoke_session(token)
        assert store.authenticate_session(token) is None
        assert store.reset_password("alice", "new-correct-horse-battery")
        assert store.authenticate_user("alice", "correct-horse-battery") is None
        assert store.authenticate_user("alice", "new-correct-horse-battery") is not None
        assert store.disable_user("alice")
        assert store.get_user("alice")["active"] is False
    finally:
        store.close()


def test_login_session_can_access_control_plane_and_logout(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    store.create_user("viewer1", "viewer-password-long", "viewer", "platform")
    server = ControlPlaneServer(store, "127.0.0.1", 0, "admin-secret")
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        status, login = _request(
            "POST",
            f"{base}/api/v1/auth/login",
            "",
            {"username": "viewer1", "password": "viewer-password-long"},
        )
        assert status == 200
        session_token = login["session_token"]
        assert session_token
        status, devices = _request(
            "GET", f"{base}/api/v1/admin/devices", session_token
        )
        assert status == 200
        assert devices == {"items": []}
        status, me = _request("GET", f"{base}/api/v1/auth/me", session_token)
        assert status == 200
        assert me["identity"]["actor_id"] == "viewer1"
        status, _ = _request(
            "POST", f"{base}/api/v1/auth/logout", session_token, {}
        )
        assert status == 200
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request("GET", f"{base}/api/v1/admin/devices", session_token)
        assert exc.value.code == 401
    finally:
        server.stop()
        store.close()


def test_login_rate_limit_and_session_expiry(tmp_path: Path) -> None:
    import time

    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    store.create_user("viewer2", "viewer-password-long", "viewer")
    server = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        login_max_failures=2,
        login_window_sec=60,
    )
    try:
        server.start()
        host, port = server.address
        base = f"http://{host}:{port}"
        for _ in range(2):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _request(
                    "POST",
                    f"{base}/api/v1/auth/login",
                    "",
                    {"username": "viewer2", "password": "wrong-password"},
                )
            assert exc.value.code == 401
        with pytest.raises(urllib.error.HTTPError) as exc:
            _request(
                "POST",
                f"{base}/api/v1/auth/login",
                "",
                {"username": "viewer2", "password": "viewer-password-long"},
            )
        assert exc.value.code == 429

        token, _, _ = store.create_session("viewer2", ttl_sec=60)
        store._connection.execute(
            "UPDATE auth_sessions SET expires_at_ms = ? WHERE token_hash = ?",
            (int(time.time() * 1000) - 1, hashlib.sha256(token.encode()).hexdigest()),
        )
        store._connection.commit()
        assert store.authenticate_session(token) is None
    finally:
        server.stop()
        store.close()


def test_user_cli_add_and_disable(tmp_path: Path, monkeypatch) -> None:
    from shelf_inspect.control_plane.cli import main as control_main

    db = tmp_path / "control.sqlite3"
    monkeypatch.setenv("SHELF_USER_PASSWORD", "local-password-long")
    assert control_main(
        [
            "user",
            "add",
            "--db",
            str(db),
            "--username",
            "cli-user",
            "--role",
            "operator",
            "--group",
            "platform",
        ]
    ) == 0
    store = ControlPlaneStore(db)
    try:
        user = store.get_user("cli-user")
        assert user["role"] == "operator"
        assert user["group"] == "platform"
    finally:
        store.close()
    assert control_main(
        ["user", "disable", "--db", str(db), "--username", "cli-user"]
    ) == 0
