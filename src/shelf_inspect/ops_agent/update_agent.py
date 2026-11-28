from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .release import (
    ReleaseManager,
    ReleaseVerificationError,
    verify_manifest,
)


class UpdateAgentError(RuntimeError):
    pass


@dataclass(frozen=True)
class UpdateOutcome:
    status: str
    version: str
    release_dir: Path
    previous_version: str | None = None


def _safe_version(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    if not safe:
        raise UpdateAgentError("release version does not contain safe filename characters")
    return safe[:120]


def _safe_extract(archive: Path, destination: Path, max_unpacked_bytes: int) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    unpacked_bytes = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if member.name in {"", "."}:
                continue
            target = (root / member.name).resolve()
            if target != root and root not in target.parents:
                raise UpdateAgentError(f"unsafe archive path: {member.name}")
            if member.issym() or member.islnk() or member.isdev():
                raise UpdateAgentError(f"unsupported archive member: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                raise UpdateAgentError(f"unsupported archive member: {member.name}")
            unpacked_bytes += member.size
            if unpacked_bytes > max_unpacked_bytes:
                raise UpdateAgentError("release archive exceeds unpacked size limit")
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise UpdateAgentError(f"cannot extract archive member: {member.name}")
            with source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)
            target.chmod(member.mode & 0o777)


def _run_hook(
    command: list[str],
    release_dir: Path,
    version: str,
    current_link: Path,
    timeout_sec: float,
) -> bool:
    if not command:
        return False
    environment = dict(os.environ)
    environment.update(
        {
            "SHELF_RELEASE_DIR": str(release_dir),
            "SHELF_RELEASE_VERSION": version,
            "SHELF_CURRENT_LINK": str(current_link),
        }
    )
    try:
        completed = subprocess.run(
            command,
            check=False,
            timeout=timeout_sec,
            env=environment,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


class DeviceUpdateAgent:
    """Download, verify, stage, activate and roll back signed releases."""

    def __init__(
        self,
        state_dir: str | Path,
        public_key_path: str | Path,
        max_download_bytes: int = 512 * 1024 * 1024,
        timeout_sec: float = 30.0,
        download_token: str | None = None,
        hook_timeout_sec: float = 120.0,
    ) -> None:
        self.root = Path(state_dir).resolve()
        self.releases_dir = self.root / "releases"
        self.downloads_dir = self.root / "downloads"
        self.current_link = self.root / "current"
        self.public_key_path = Path(public_key_path).resolve()
        self.max_download_bytes = max_download_bytes
        self.timeout_sec = timeout_sec
        self.download_token = download_token
        self.hook_timeout_sec = hook_timeout_sec
        self.manager = ReleaseManager(self.root / "ops")
        self.releases_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)

    def _download(self, url: str, destination: Path, retry_without_range: bool = True) -> None:
        part = Path(str(destination) + ".part")
        existing = part.stat().st_size if part.is_file() else 0
        if existing > self.max_download_bytes:
            part.unlink(missing_ok=True)
            raise UpdateAgentError("partial release download exceeds configured limit")
        headers: dict[str, str] = {}
        if self.download_token:
            headers["Authorization"] = f"Bearer {self.download_token}"
        if existing:
            headers["Range"] = f"bytes={existing}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout_sec)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and existing and retry_without_range:
                part.unlink(missing_ok=True)
                return self._download(url, destination, retry_without_range=False)
            raise UpdateAgentError(f"release download failed: HTTP {exc.code}") from exc
        except Exception as exc:
            raise UpdateAgentError(f"release download failed: {exc}") from exc

        try:
            status = int(getattr(response, "status", 200))
            append = status == 206 and existing > 0
            if append:
                content_range = response.headers.get("Content-Range", "")
                try:
                    start = int(content_range.split()[1].split("-", 1)[0])
                except (IndexError, ValueError) as exc:
                    part.unlink(missing_ok=True)
                    raise UpdateAgentError("invalid Content-Range from release server") from exc
                if start != existing:
                    part.unlink(missing_ok=True)
                    raise UpdateAgentError("release server resumed at an unexpected offset")
            else:
                existing = 0
            total = existing
            with response, part.open("ab" if append else "wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_download_bytes:
                        handle.close()
                        part.unlink(missing_ok=True)
                        raise UpdateAgentError("release download exceeds configured limit")
                    handle.write(chunk)
            os.replace(part, destination)
        except UpdateAgentError:
            raise
        except Exception as exc:
            raise UpdateAgentError(f"release download interrupted: {exc}") from exc
        finally:
            response.close()

    def stage(self, update: dict[str, Any]) -> Path:
        version = str(update.get("release_version") or "")
        download_url = str(update.get("download_url") or "")
        expected_manifest = update.get("manifest")
        if not version or not download_url or not isinstance(expected_manifest, dict):
            raise UpdateAgentError("update requires release_version, download_url and manifest")
        parsed_url = urlparse(download_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise UpdateAgentError("download_url must be an http(s) URL")
        safe_version = _safe_version(version)
        target = self.releases_dir / safe_version
        if target.exists():
            if self.current_link.exists() and self.current_link.resolve() == target:
                return target
            raise UpdateAgentError(f"release is already staged: {version}")

        staging = self.releases_dir / f".staging-{uuid.uuid4().hex}"
        archive = self.downloads_dir / f"{safe_version}.tar.gz"
        download_complete = False
        try:
            self._download(download_url, archive)
            download_complete = True
            _safe_extract(
                archive,
                staging,
                max_unpacked_bytes=max(self.max_download_bytes * 4, 1024),
            )
            manifest = staging / "manifest.json"
            if not manifest.is_file():
                raise UpdateAgentError("release archive does not contain manifest.json")
            verified = verify_manifest(
                manifest_path=manifest,
                base_dir=staging,
                require_signature=True,
                public_key_path=self.public_key_path,
            )
            if verified.version != version:
                raise UpdateAgentError(
                    f"manifest version {verified.version!r} does not match update {version!r}"
                )
            if verified.manifest != expected_manifest:
                raise UpdateAgentError("downloaded manifest does not match control-plane metadata")
            os.replace(staging, target)
            return target
        except ReleaseVerificationError as exc:
            raise UpdateAgentError(f"release verification failed: {exc}") from exc
        finally:
            if download_complete:
                archive.unlink(missing_ok=True)
                Path(str(archive) + ".part").unlink(missing_ok=True)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def apply(
        self,
        update: dict[str, Any],
        healthcheck_command: list[str] | str,
        rollback_command: list[str] | str | None = None,
    ) -> UpdateOutcome:
        version = str(update.get("release_version") or "")
        release_dir = self.stage(update)
        previous = self.current_link.resolve() if self.current_link.exists() else None
        previous_version = previous.name if previous is not None else None
        if isinstance(healthcheck_command, str):
            healthcheck_command = shlex.split(healthcheck_command)
        if isinstance(rollback_command, str):
            rollback_command = shlex.split(rollback_command)

        def healthcheck() -> bool:
            return _run_hook(
                healthcheck_command,
                release_dir,
                version,
                self.current_link,
                self.hook_timeout_sec,
            )

        try:
            self.manager.activate(
                release_dir=release_dir,
                current_link=self.current_link,
                healthcheck=healthcheck,
            )
        except Exception as exc:
            if previous is not None and rollback_command:
                _run_hook(
                    rollback_command,
                    previous,
                    previous_version or "unknown",
                    self.current_link,
                    self.hook_timeout_sec,
                )
            if release_dir.exists() and release_dir != previous:
                failed = self.releases_dir / f".failed-{release_dir.name}-{uuid.uuid4().hex[:8]}"
                try:
                    os.replace(release_dir, failed)
                except OSError:
                    pass
            raise UpdateAgentError(f"release activation failed and was rolled back: {exc}") from exc

        state = {
            "version": version,
            "release_dir": str(release_dir),
            "previous_version": previous_version,
            "applied_at": datetime.now(timezone.utc).isoformat(),
        }
        state_path = self.root / "state.json"
        state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        state_path.chmod(0o600)
        self._prune_releases(keep={release_dir, previous} if previous else {release_dir})
        return UpdateOutcome(
            status="applied",
            version=version,
            release_dir=release_dir,
            previous_version=previous_version,
        )

    def _prune_releases(self, keep: set[Path], keep_count: int = 3) -> None:
        releases = sorted(
            (path for path in self.releases_dir.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        retained: set[Path] = set()
        for path in releases:
            if path in keep or len(retained) < max(keep_count - len(keep), 0):
                retained.add(path)
        for path in releases:
            if path in retained:
                continue
            if self.current_link.exists() and self.current_link.resolve() == path:
                continue
            shutil.rmtree(path, ignore_errors=True)


__all__ = ["DeviceUpdateAgent", "UpdateAgentError", "UpdateOutcome"]
