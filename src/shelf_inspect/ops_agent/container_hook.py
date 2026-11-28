from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any


class ContainerUpdateError(RuntimeError):
    pass


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]
HealthChecker = Callable[[str, str | None], bool]


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _upsert_env(path: Path, updates: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                output.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        output.append(line)
    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _default_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _default_health_checker(url: str, token: str | None) -> bool:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=3) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            return False
        return False
    except Exception:
        return False


class ContainerUpdateHook:
    """Apply a staged release image and configuration through Docker Compose."""

    def __init__(
        self,
        install_dir: str | Path,
        health_url: str,
        compose_file: str | Path | None = None,
        env_file: str | Path | None = None,
        docker_binary: str | None = None,
        timeout_sec: float = 120.0,
        poll_interval_sec: float = 2.0,
        runner: Runner | None = None,
        health_checker: HealthChecker | None = None,
    ) -> None:
        self.install_dir = Path(install_dir).resolve()
        self.health_url = health_url
        self.compose_file = (
            Path(compose_file).resolve()
            if compose_file
            else self.install_dir / "docker" / "docker-compose.yml"
        )
        self.env_file = Path(env_file).resolve() if env_file else self.install_dir / ".env"
        self.docker_binary = docker_binary or os.environ.get("SHELF_DOCKER_BIN", "docker")
        self.timeout_sec = timeout_sec
        self.poll_interval_sec = poll_interval_sec
        self.runner = runner or _default_runner
        self.health_checker = health_checker or _default_health_checker
        self.backup_env = self.install_dir / ".update-backup.env"
        self.lock_file = self.install_dir / ".update.lock"

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.install_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_file.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _run(self, command: list[str]) -> None:
        completed = self.runner(command)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise ContainerUpdateError(
                f"command failed ({completed.returncode}): {' '.join(command)}: {detail[:1000]}"
            )

    def _load_release_metadata(self, release_dir: Path) -> tuple[str, str, str]:
        env = _read_env(release_dir / "release.env")
        image_tag = env.get("SHELF_IMAGE_TAG", "")
        if not image_tag:
            raise ContainerUpdateError("release.env is missing SHELF_IMAGE_TAG")
        config_dir = release_dir / "config"
        weights_dir = release_dir / "weights"
        if not config_dir.is_dir() or not weights_dir.is_dir():
            raise ContainerUpdateError("release must contain config/ and weights/")
        images = sorted((release_dir / "images").glob("*.tar"))
        if not images:
            raise ContainerUpdateError("release must contain at least one images/*.tar")
        return image_tag, str(config_dir), str(weights_dir)

    def _wait_ready(self) -> bool:
        deadline = time.monotonic() + self.timeout_sec
        token = _read_env(self.env_file).get("SHELF_API_TOKEN") or None
        while time.monotonic() < deadline:
            if self.health_checker(self.health_url, token):
                return True
            time.sleep(self.poll_interval_sec)
        return False

    def apply(self, release_dir: str | Path, version: str) -> dict[str, Any]:
        release = Path(release_dir).resolve()
        with self._locked():
            image_tag, config_dir, weights_dir = self._load_release_metadata(release)
            if not self.env_file.is_file():
                raise ContainerUpdateError(f"environment file not found: {self.env_file}")
            shutil.copy2(self.env_file, self.backup_env)
            self.backup_env.chmod(0o600)
            for image in sorted((release / "images").glob("*.tar")):
                self._run([self.docker_binary, "load", "-i", str(image)])
            _upsert_env(
                self.env_file,
                {
                    "SHELF_IMAGE_TAG": image_tag,
                    "SHELF_CONFIG_DIR": config_dir,
                    "SHELF_WEIGHTS_DIR": weights_dir,
                },
            )
            self._run(
                [
                    self.docker_binary,
                    "compose",
                    "--env-file",
                    str(self.env_file),
                    "-f",
                    str(self.compose_file),
                    "up",
                    "-d",
                    "--force-recreate",
                    "shelf-inspect",
                ]
            )
            if not self._wait_ready():
                raise ContainerUpdateError(
                    f"new release {version} did not become ready at {self.health_url}"
                )
            return {
                "status": "applied",
                "version": version,
                "image_tag": image_tag,
                "config_dir": config_dir,
                "weights_dir": weights_dir,
            }

    def rollback(self, previous_release_dir: str | Path, previous_version: str) -> dict[str, Any]:
        with self._locked():
            if not self.backup_env.is_file():
                raise ContainerUpdateError("previous environment backup is missing")
            shutil.copy2(self.backup_env, self.env_file)
            self.env_file.chmod(0o600)
            self._run(
                [
                    self.docker_binary,
                    "compose",
                    "--env-file",
                    str(self.env_file),
                    "-f",
                    str(self.compose_file),
                    "up",
                    "-d",
                    "--force-recreate",
                    "shelf-inspect",
                ]
            )
            if not self._wait_ready():
                raise ContainerUpdateError(
                    f"rollback to {previous_version} did not become ready at {self.health_url}"
                )
            return {
                "status": "rolled_back",
                "version": previous_version,
                "previous_release_dir": str(Path(previous_release_dir).resolve()),
            }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shelf-container-hook")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("apply", "rollback"):
        item = sub.add_parser(command)
        item.add_argument("--install-dir", required=True)
        item.add_argument("--health-url", default="http://127.0.0.1:8080/readyz")
        item.add_argument("--compose-file", default=None)
        item.add_argument("--env-file", default=None)
        item.add_argument("--timeout-sec", type=float, default=120.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    release_dir = os.environ.get("SHELF_RELEASE_DIR", "")
    version = os.environ.get("SHELF_RELEASE_VERSION", "")
    if not release_dir or not version:
        print("error: SHELF_RELEASE_DIR and SHELF_RELEASE_VERSION are required", file=sys.stderr)
        return 2
    hook = ContainerUpdateHook(
        install_dir=args.install_dir,
        health_url=args.health_url,
        compose_file=args.compose_file,
        env_file=args.env_file,
        timeout_sec=args.timeout_sec,
    )
    try:
        if args.command == "apply":
            result = hook.apply(release_dir, version)
        else:
            result = hook.rollback(release_dir, version)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ContainerUpdateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ContainerUpdateError", "ContainerUpdateHook"]
