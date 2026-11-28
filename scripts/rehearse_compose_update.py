#!/usr/bin/env python3
from __future__ import annotations

import argparse
import functools
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from shelf_inspect.ops_agent.container_hook import _read_env  # noqa: E402
from shelf_inspect.ops_agent.release import build_signed_manifest  # noqa: E402
from shelf_inspect.ops_agent.update_agent import (  # noqa: E402
    DeviceUpdateAgent,
    UpdateAgentError,
)


class RehearsalError(RuntimeError):
    pass


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(command: list[str], *, timeout: float = 180.0) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RehearsalError(
            f"command failed ({completed.returncode}): {' '.join(command)}: {detail[:1500]}"
        )
    return completed


def _write_keys(directory: Path) -> tuple[Path, Path]:
    private_key = Ed25519PrivateKey.generate()
    private_path = directory / "release-private.pem"
    public_path = directory / "release-public.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    private_path.chmod(0o600)
    public_path.chmod(0o644)
    return private_path, public_path


def _patch_api_port(config_dir: Path, port: int) -> None:
    path = config_dir / "app_config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["api"]["port"] = port
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _link_or_copy(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def _build_release(
    work: Path,
    serving: Path,
    version: str,
    image_tag: str,
    image_archive: Path,
    private_key: Path,
    api_port: int,
) -> tuple[dict[str, Any], Path]:
    bundle = work / "bundles" / version
    shutil.copytree(ROOT / "config", bundle / "config")
    shutil.copytree(ROOT / "weights", bundle / "weights")
    (bundle / "images").mkdir()
    _link_or_copy(image_archive, bundle / "images" / f"rt-fde-shelf-inspect-{version}.tar")
    (bundle / "release.env").write_text(
        f"SHELF_IMAGE_TAG={image_tag}\nSHELF_SIGNED=1\n",
        encoding="utf-8",
    )
    _patch_api_port(bundle / "config", api_port)
    manifest_path = build_signed_manifest(bundle, version, private_key)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    archive_path = serving / f"rt-fde-shelf-inspect-{version}.tar.gz"
    with tarfile.open(archive_path, "w:gz", compresslevel=1) as archive:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=str(path.relative_to(bundle)))
    return manifest, archive_path


def _url_request(url: str, token: str | None = None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read())


def _wait_ready(url: str, token: str, timeout_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_error = ""
    while time.monotonic() < deadline:
        try:
            body = _url_request(url, token)
            if body.get("ready") is True:
                return body
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise RehearsalError(f"service did not become ready: {last_error}")


def _compose_command(
    docker: str,
    env_file: Path,
    compose_file: Path,
    action: str,
) -> list[str]:
    command = [
        docker,
        "compose",
        "--env-file",
        str(env_file),
        "-f",
        str(compose_file),
        action,
    ]
    if action == "up":
        command.extend(["-d", "--force-recreate", "shelf-inspect"])
    elif action == "down":
        command.extend(["--remove-orphans"])
    return command


def _prepare_install(
    work: Path,
    healthy_port: int,
    docker: str,
    base_tag: str,
) -> tuple[Path, Path, str]:
    install = work / "install"
    (install / "docker").mkdir(parents=True)
    (install / "certs").mkdir()
    (install / "data").mkdir()
    shutil.copytree(ROOT / "config", install / "config")
    shutil.copytree(ROOT / "weights", install / "weights")
    _patch_api_port(install / "config", healthy_port)
    project = f"rt-fde-shelf-rehearsal-{os.getpid()}-{int(time.time())}"
    compose_text = (ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    compose_text = f"name: {project}\n" + compose_text.split("\n", 1)[1]
    compose_file = install / "docker" / "docker-compose.yml"
    compose_file.write_text(compose_text, encoding="utf-8")
    token = f"rehearsal-{os.urandom(16).hex()}"
    env_file = install / ".env"
    env_file.write_text(
        "\n".join(
            [
                f"SHELF_IMAGE_TAG={base_tag}",
                f"SHELF_API_TOKEN={token}",
                f"SHELF_UID={os.getuid()}",
                f"SHELF_GID={os.getgid()}",
                f"SHELF_CONFIG_DIR={install / 'config'}",
                f"SHELF_WEIGHTS_DIR={install / 'weights'}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    _run(_compose_command(docker, env_file, compose_file, "up"), timeout=180)
    return install, compose_file, token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a real Docker Compose update success/failure rollback rehearsal."
    )
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--health-timeout-sec", type=float, default=25.0)
    args = parser.parse_args(argv)

    compose_version = _run([args.docker, "compose", "version"], timeout=30).stdout.strip()
    healthy_port = _free_port()
    wrong_port = _free_port()
    while wrong_port == healthy_port:
        wrong_port = _free_port()
    health_url = f"http://127.0.0.1:{healthy_port}/readyz"
    project = f"rt-fde-shelf-rehearsal-{os.getpid()}-{int(time.time())}"
    base_tag = f"{project}-base"
    good_tag = f"{project}-good"
    bad_tag = f"{project}-bad"
    base_image = f"rt-fde-shelf-inspect:{base_tag}"
    good_image = f"rt-fde-shelf-inspect:{good_tag}"
    bad_image = f"rt-fde-shelf-inspect:{bad_tag}"

    with tempfile.TemporaryDirectory(prefix="shelf-compose-rehearsal-") as temp:
        work = Path(temp)
        keys = work / "keys"
        serving = work / "serving"
        keys.mkdir()
        serving.mkdir()
        private_key, public_key = _write_keys(keys)
        compose_file: Path | None = None
        env_file: Path | None = None

        try:
            _run(
                [
                    args.docker,
                    "build",
                    "-f",
                    str(ROOT / "docker" / "Dockerfile"),
                    "-t",
                    base_image,
                    str(ROOT),
                ],
                timeout=600,
            )
            _run([args.docker, "tag", base_image, good_image])
            _run([args.docker, "tag", base_image, bad_image])
            good_image_archive = work / "good-image.tar"
            bad_image_archive = work / "bad-image.tar"
            _run([args.docker, "save", "-o", str(good_image_archive), good_image], timeout=300)
            _run([args.docker, "save", "-o", str(bad_image_archive), bad_image], timeout=300)

            install = work / "install"
            compose_file = install / "docker" / "docker-compose.yml"
            env_file = install / ".env"
            started_at = time.monotonic()
            install, compose_file, token = _prepare_install(
                work, healthy_port, args.docker, base_tag
            )
            initial_ready = _wait_ready(health_url, token, args.health_timeout_sec)
            initial_ready_ms = round((time.monotonic() - started_at) * 1000)

            good_manifest, good_archive = _build_release(
                work,
                serving,
                "0.1.1-rehearsal",
                good_tag,
                good_image_archive,
                private_key,
                healthy_port,
            )
            bad_manifest, bad_archive = _build_release(
                work,
                serving,
                "0.1.2-rehearsal",
                bad_tag,
                bad_image_archive,
                private_key,
                wrong_port,
            )

            file_server = ThreadingHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(QuietHandler, directory=str(serving)),
            )
            server_thread = threading.Thread(target=file_server.serve_forever, daemon=True)
            server_thread.start()
            host, port = file_server.server_address
            base_url = f"http://{host}:{port}"

            hook_command = [
                sys.executable,
                "-m",
                "shelf_inspect.ops_agent.container_hook",
                "apply",
                "--install-dir",
                str(install),
                "--health-url",
                health_url,
                "--timeout-sec",
                str(args.health_timeout_sec),
            ]
            rollback_command = [
                sys.executable,
                "-m",
                "shelf_inspect.ops_agent.container_hook",
                "rollback",
                "--install-dir",
                str(install),
                "--health-url",
                health_url,
                "--timeout-sec",
                str(args.health_timeout_sec),
            ]
            agent = DeviceUpdateAgent(
                work / "update-state",
                public_key,
                timeout_sec=20,
                hook_timeout_sec=args.health_timeout_sec + 15,
                download_concurrency=2,
                min_parallel_download_bytes=1,
            )
            try:
                good_started = time.monotonic()
                outcome = agent.apply(
                    {
                        "release_version": "0.1.1-rehearsal",
                        "download_url": f"{base_url}/{good_archive.name}",
                        "manifest": good_manifest,
                    },
                    healthcheck_command=hook_command,
                    rollback_command=rollback_command,
                )
                good_update_ms = round((time.monotonic() - good_started) * 1000)
                good_ready = _wait_ready(health_url, token, args.health_timeout_sec)
                env_after_good = _read_env(env_file)
                if env_after_good.get("SHELF_IMAGE_TAG") != good_tag:
                    raise RehearsalError("healthy update did not switch the image tag")

                bad_started = time.monotonic()
                try:
                    agent.apply(
                        {
                            "release_version": "0.1.2-rehearsal",
                            "download_url": f"{base_url}/{bad_archive.name}",
                            "manifest": bad_manifest,
                        },
                        healthcheck_command=hook_command,
                        rollback_command=rollback_command,
                    )
                except UpdateAgentError as exc:
                    bad_error = str(exc)
                else:
                    raise RehearsalError("unhealthy release unexpectedly became active")
                bad_rollback_ms = round((time.monotonic() - bad_started) * 1000)
                rollback_ready = _wait_ready(health_url, token, args.health_timeout_sec)
                env_after_rollback = _read_env(env_file)
                current = work / "update-state" / "current"
                if current.resolve() != outcome.release_dir:
                    raise RehearsalError("current release did not roll back to the healthy version")
                if env_after_rollback.get("SHELF_IMAGE_TAG") != good_tag:
                    raise RehearsalError("compose environment did not roll back to the healthy image")
                if rollback_ready.get("config_hash") != good_ready.get("config_hash"):
                    raise RehearsalError("rolled-back config hash differs from the healthy release")
                if "rollback failed" in bad_error:
                    raise RehearsalError(bad_error)

                report = {
                    "status": "passed",
                    "compose_version": compose_version,
                    "image": base_image,
                    "initial_ready_ms": initial_ready_ms,
                    "good_version": outcome.version,
                    "good_update_ms": good_update_ms,
                    "good_config_hash": good_ready.get("config_hash"),
                    "bad_version": "0.1.2-rehearsal",
                    "bad_error": bad_error,
                    "automatic_rollback_ms": bad_rollback_ms,
                    "rollback_config_hash": rollback_ready.get("config_hash"),
                    "initial_config_hash": initial_ready.get("config_hash"),
                    "image_tag_after_rollback": env_after_rollback.get("SHELF_IMAGE_TAG"),
                }
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0
            finally:
                file_server.shutdown()
                file_server.server_close()
                server_thread.join(timeout=5)
        finally:
            if env_file is not None and compose_file is not None and compose_file.is_file():
                try:
                    _run(
                        _compose_command(args.docker, env_file, compose_file, "down"),
                        timeout=120,
                    )
                except Exception as exc:
                    print(f"warning: compose cleanup failed: {exc}", file=sys.stderr)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RehearsalError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
