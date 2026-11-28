from __future__ import annotations

import functools
import io
import json
import os
import tarfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from shelf_inspect.ops_agent.release import build_signed_manifest
from shelf_inspect.ops_agent.update_agent import DeviceUpdateAgent, UpdateAgentError


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return None


def _keys(tmp_path: Path) -> tuple[Path, Path]:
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
    return private_path, public_path


def _release_tar(
    tmp_path: Path,
    version: str,
    private_key: Path,
    serving_dir: Path,
) -> tuple[dict, str]:
    bundle = tmp_path / f"bundle-{version}"
    bundle.mkdir()
    (bundle / "config").mkdir()
    (bundle / "config" / "app.json").write_text('{"site":"test"}', encoding="utf-8")
    (bundle / "weights").mkdir()
    (bundle / "weights" / "model.bin").write_bytes(version.encode())
    manifest_path = build_signed_manifest(bundle, version, private_key)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    archive_name = f"release-{version}.tar.gz"
    serving_dir.mkdir(exist_ok=True)
    with tarfile.open(serving_dir / archive_name, "w:gz") as archive:
        for path in bundle.rglob("*"):
            archive.add(path, arcname=path.relative_to(bundle))
    return manifest, archive_name


def _server(directory: Path) -> tuple[ThreadingHTTPServer, str]:
    handler = functools.partial(QuietHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


def test_update_agent_applies_signed_release(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    serving = tmp_path / "serving"
    manifest, archive_name = _release_tar(tmp_path, "1.0.0", private_key, serving)
    server, base = _server(serving)
    try:
        agent = DeviceUpdateAgent(tmp_path / "updates", public_key, timeout_sec=5)
        outcome = agent.apply(
            {
                "release_version": "1.0.0",
                "download_url": f"{base}/{archive_name}",
                "manifest": manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        assert outcome.version == "1.0.0"
        assert (tmp_path / "updates" / "current").resolve() == outcome.release_dir
        assert (outcome.release_dir / "weights" / "model.bin").read_text() == "1.0.0"
        state = json.loads((tmp_path / "updates" / "state.json").read_text())
        assert state["version"] == "1.0.0"
    finally:
        server.shutdown()
        server.server_close()


def test_update_agent_rolls_back_failed_healthcheck(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    serving = tmp_path / "serving"
    first_manifest, first_archive = _release_tar(tmp_path, "1.0.0", private_key, serving)
    second_manifest, second_archive = _release_tar(tmp_path, "2.0.0", private_key, serving)
    server, base = _server(serving)
    try:
        agent = DeviceUpdateAgent(tmp_path / "updates", public_key, timeout_sec=5)
        first = agent.apply(
            {
                "release_version": "1.0.0",
                "download_url": f"{base}/{first_archive}",
                "manifest": first_manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        with pytest.raises(UpdateAgentError, match="rolled back"):
            agent.apply(
                {
                    "release_version": "2.0.0",
                    "download_url": f"{base}/{second_archive}",
                    "manifest": second_manifest,
                },
                healthcheck_command=["/bin/false"],
                rollback_command=["/bin/true"],
            )
        assert (tmp_path / "updates" / "current").resolve() == first.release_dir
        assert (first.release_dir / "weights" / "model.bin").read_text() == "1.0.0"
        retried = agent.apply(
            {
                "release_version": "2.0.0",
                "download_url": f"{base}/{second_archive}",
                "manifest": second_manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        assert (tmp_path / "updates" / "current").resolve() == retried.release_dir
    finally:
        server.shutdown()
        server.server_close()


def test_update_agent_reports_rollback_command_failure(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    serving = tmp_path / "serving"
    first_manifest, first_archive = _release_tar(tmp_path, "1.0.0", private_key, serving)
    second_manifest, second_archive = _release_tar(tmp_path, "2.0.0", private_key, serving)
    server, base = _server(serving)
    try:
        agent = DeviceUpdateAgent(tmp_path / "updates", public_key, timeout_sec=5)
        first = agent.apply(
            {
                "release_version": "1.0.0",
                "download_url": f"{base}/{first_archive}",
                "manifest": first_manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        with pytest.raises(UpdateAgentError, match="rollback failed"):
            agent.apply(
                {
                    "release_version": "2.0.0",
                    "download_url": f"{base}/{second_archive}",
                    "manifest": second_manifest,
                },
                healthcheck_command=["/bin/false"],
                rollback_command=["/bin/false"],
            )
        assert (tmp_path / "updates" / "current").resolve() == first.release_dir
    finally:
        server.shutdown()
        server.server_close()


def test_update_agent_rejects_archive_path_traversal(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    serving = tmp_path / "serving"
    serving.mkdir()
    archive_name = "malicious.tar.gz"
    with tarfile.open(serving / archive_name, "w:gz") as archive:
        payload = b"outside"
        info = tarfile.TarInfo("../outside.txt")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    server, base = _server(serving)
    try:
        agent = DeviceUpdateAgent(tmp_path / "updates", public_key, timeout_sec=5)
        with pytest.raises(UpdateAgentError, match="unsafe archive path"):
            agent.stage(
                {
                    "release_version": "9.9.9",
                    "download_url": f"{base}/{archive_name}",
                    "manifest": {"version": "9.9.9"},
                }
            )
        assert not (tmp_path / "outside.txt").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_update_agent_rejects_non_http_download_url(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    _private, public_key = _keys(tmp_path)
    agent = DeviceUpdateAgent(tmp_path / "updates", public_key)
    with pytest.raises(UpdateAgentError, match="http"):
        agent.stage(
            {
                "release_version": "1.0.0",
                "download_url": "file:///tmp/release.tar.gz",
                "manifest": {"version": "1.0.0"},
            }
        )


class RangeHandler(SimpleHTTPRequestHandler):
    range_headers: list[str] = []
    payload = b""

    def log_message(self, fmt: str, *args: object) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802
        range_header = self.headers.get("Range", "")
        self.range_headers.append(range_header)
        start = 0
        if range_header.startswith("bytes="):
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
        body = self.payload[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        if start:
            self.send_header(
                "Content-Range",
                f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}",
            )
        self.end_headers()
        self.wfile.write(body)


def test_update_agent_resumes_partial_download(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    serving = tmp_path / "serving"
    manifest, archive_name = _release_tar(tmp_path, "3.0.0", private_key, serving)
    archive_bytes = (serving / archive_name).read_bytes()
    RangeHandler.payload = archive_bytes
    RangeHandler.range_headers = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        agent = DeviceUpdateAgent(tmp_path / "updates", public_key, timeout_sec=5)
        part = agent.downloads_dir / "3.0.0.tar.gz.part"
        split = len(archive_bytes) // 2
        part.write_bytes(archive_bytes[:split])
        outcome = agent.apply(
            {
                "release_version": "3.0.0",
                "download_url": f"http://{host}:{port}/{archive_name}",
                "manifest": manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        assert outcome.version == "3.0.0"
        assert RangeHandler.range_headers == [f"bytes={split}-"]
        assert not part.exists()
        assert not (agent.downloads_dir / "3.0.0.tar.gz").exists()
    finally:
        server.shutdown()
        server.server_close()


class ParallelRangeHandler(SimpleHTTPRequestHandler):
    range_headers: list[str] = []
    payload = b""

    def log_message(self, fmt: str, *args: object) -> None:
        return None

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        range_header = self.headers.get("Range", "")
        self.range_headers.append(range_header)
        if not range_header.startswith("bytes="):
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.payload)))
            self.end_headers()
            self.wfile.write(self.payload)
            return
        start_text, end_text = range_header.removeprefix("bytes=").split("-", 1)
        start = int(start_text)
        end = int(end_text) if end_text else len(self.payload) - 1
        body = self.payload[start : end + 1]
        self.send_response(206)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
        self.end_headers()
        self.wfile.write(body)


def test_update_agent_parallel_chunk_download(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    private_key, public_key = _keys(tmp_path)
    bundle = tmp_path / "bundle-4.0.0"
    (bundle / "config").mkdir(parents=True)
    (bundle / "weights").mkdir()
    (bundle / "config" / "app.json").write_text("{}", encoding="utf-8")
    (bundle / "weights" / "model.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    manifest_path = build_signed_manifest(bundle, "4.0.0", private_key)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    serving = tmp_path / "serving"
    serving.mkdir()
    archive_name = "release-4.0.0.tar.gz"
    with tarfile.open(serving / archive_name, "w:gz") as archive:
        for path in bundle.rglob("*"):
            archive.add(path, arcname=path.relative_to(bundle))
    ParallelRangeHandler.payload = (serving / archive_name).read_bytes()
    ParallelRangeHandler.range_headers = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), ParallelRangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        agent = DeviceUpdateAgent(
            tmp_path / "updates",
            public_key,
            timeout_sec=5,
            download_concurrency=4,
            min_parallel_download_bytes=1,
        )
        outcome = agent.apply(
            {
                "release_version": "4.0.0",
                "download_url": f"http://{host}:{port}/{archive_name}",
                "manifest": manifest,
            },
            healthcheck_command=["/bin/true"],
        )
        assert outcome.version == "4.0.0"
        assert len(ParallelRangeHandler.range_headers) >= 2
        assert not (agent.downloads_dir / "4.0.0.tar.gz.chunks").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_bandwidth_limiter_schedules_delays() -> None:
    from shelf_inspect.ops_agent.downloader import BandwidthLimiter

    delays: list[float] = []
    limiter = BandwidthLimiter(1000, clock=lambda: 0.0, sleeper=delays.append)
    limiter.consume(500)
    limiter.consume(500)
    assert delays == [0.5, 1.0]
