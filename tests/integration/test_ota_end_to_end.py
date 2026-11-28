from __future__ import annotations

import functools
import json
import tarfile
import threading
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from shelf_inspect.control_plane.client import ControlPlaneClient
from shelf_inspect.control_plane.server import ControlPlaneServer
from shelf_inspect.control_plane.store import ControlPlaneStore
from shelf_inspect.ops_agent.release import build_signed_manifest
from shelf_inspect.ops_agent.update_agent import DeviceUpdateAgent


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return None


def _request(method: str, url: str, token: str, body: dict | None = None) -> dict:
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
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def test_signed_release_flows_from_control_plane_to_device(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    private_path = tmp_path / "private.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_path = tmp_path / "public.pem"
    public_path.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    bundle = tmp_path / "bundle"
    (bundle / "config").mkdir(parents=True)
    (bundle / "weights").mkdir()
    (bundle / "config" / "site.json").write_text("{}", encoding="utf-8")
    (bundle / "weights" / "model.bin").write_bytes(b"release-model")
    manifest_path = build_signed_manifest(bundle, "2.0.0", private_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    serving = tmp_path / "serving"
    serving.mkdir()
    archive_path = serving / "release-2.0.0.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        for path in bundle.rglob("*"):
            archive.add(path, arcname=path.relative_to(bundle))

    file_handler = functools.partial(QuietHandler, directory=str(serving))
    file_server = ThreadingHTTPServer(("127.0.0.1", 0), file_handler)
    file_thread = threading.Thread(target=file_server.serve_forever, daemon=True)
    file_thread.start()
    file_host, file_port = file_server.server_address

    store = ControlPlaneStore(tmp_path / "control.sqlite3")
    control = ControlPlaneServer(
        store,
        "127.0.0.1",
        0,
        "admin-secret",
        release_public_key=str(public_path),
        require_signed_releases=True,
    )
    try:
        control.start()
        host, port = control.address
        base = f"http://{host}:{port}"
        registered = _request(
            "POST",
            f"{base}/api/v1/admin/devices",
            "admin-secret",
            {"device_id": "edge-e2e", "site_id": "store-e2e", "ring": "pilot"},
        )
        token = registered["device_token"]
        _request(
            "POST",
            f"{base}/api/v1/admin/releases",
            "admin-secret",
            {
                "version": "2.0.0",
                "manifest": manifest,
                "download_url": f"http://{file_host}:{file_port}/{archive_path.name}",
            },
        )
        _request(
            "POST",
            f"{base}/api/v1/admin/rollouts",
            "admin-secret",
            {"release_version": "2.0.0", "rings": ["pilot"], "percentage": 100},
        )

        client = ControlPlaneClient(base, token)
        response = client.check_update("1.0.0", {"ready": True})
        update = response["update"]
        agent = DeviceUpdateAgent(tmp_path / "updates", public_path, timeout_sec=5)
        outcome = agent.apply(update, healthcheck_command=["/bin/true"])
        assert outcome.version == "2.0.0"
        client.heartbeat("2.0.0", {"ready": True, "update": "applied"})

        devices = _request("GET", f"{base}/api/v1/admin/devices", "admin-secret")
        device = next(item for item in devices["items"] if item["device_id"] == "edge-e2e")
        assert device["current_version"] == "2.0.0"
        assert client.check_update("2.0.0", {"ready": True})["update"] is None

        audit = _request("GET", f"{base}/api/v1/admin/audit?limit=50", "admin-secret")
        actions = {item["action"] for item in audit["items"]}
        assert {"device_registered", "release_published", "rollout_created", "version_changed"} <= actions
    finally:
        control.stop()
        store.close()
        file_server.shutdown()
        file_server.server_close()
