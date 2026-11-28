from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ReleaseVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class VerifiedRelease:
    version: str
    manifest: dict[str, Any]
    signed: bool
    base_dir: Path


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative_path(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ReleaseVerificationError(f"unsafe manifest path: {raw}")
    return path


def _canonical_manifest(manifest: dict[str, Any]) -> bytes:
    unsigned = {key: value for key, value in manifest.items() if key != "signature"}
    return json.dumps(
        unsigned,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _verify_signature(manifest: dict[str, Any], public_key_path: str | Path) -> None:
    signature_b64 = manifest.get("signature")
    if not isinstance(signature_b64, str) or not signature_b64:
        raise ReleaseVerificationError("release signature is missing")
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ReleaseVerificationError(
            "signature verification requires the optional 'crypto' dependency"
        ) from exc
    key_path = Path(public_key_path)
    if not key_path.is_file():
        raise ReleaseVerificationError(f"public key not found: {key_path}")
    try:
        key = serialization.load_pem_public_key(key_path.read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise ReleaseVerificationError("public key is not Ed25519")
        signature = base64.b64decode(signature_b64, validate=True)
        key.verify(signature, _canonical_manifest(manifest))
    except ReleaseVerificationError:
        raise
    except Exception as exc:
        raise ReleaseVerificationError("release signature verification failed") from exc


def verify_manifest_signature(
    manifest: dict[str, Any],
    public_key_path: str | Path,
) -> None:
    """Verify an in-memory manifest signature without requiring bundle files."""
    _verify_signature(manifest, public_key_path)


def build_signed_manifest(
    bundle_dir: str | Path,
    version: str,
    private_key_path: str | Path,
    output_path: str | Path | None = None,
    extra: dict[str, Any] | None = None,
) -> Path:
    root = Path(bundle_dir).resolve()
    if not root.is_dir():
        raise ReleaseVerificationError(f"bundle directory not found: {root}")
    if not version:
        raise ReleaseVerificationError("version is required")
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise ReleaseVerificationError(
            "manifest signing requires the optional 'crypto' dependency"
        ) from exc
    key_path = Path(private_key_path)
    if not key_path.is_file():
        raise ReleaseVerificationError(f"private key not found: {key_path}")
    output = Path(output_path).resolve() if output_path else root / "manifest.json"
    ignored_names = {"manifest.json", "SHA256SUMS"}
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if path.name in ignored_names or path.suffix == ".sig":
            continue
        if path.resolve() == output:
            continue
        files[path.relative_to(root).as_posix()] = sha256_file(path)
    if not files:
        raise ReleaseVerificationError("bundle contains no files to sign")
    unsigned: dict[str, Any] = {
        "schema_version": "1.0",
        "version": version,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "files": files,
    }
    if extra:
        unsigned.update(extra)
    private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ReleaseVerificationError("private key is not Ed25519")
    signature = private_key.sign(_canonical_manifest(unsigned))
    manifest = {**unsigned, "signature": base64.b64encode(signature).decode("ascii")}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return output


def verify_manifest(
    manifest_path: str | Path,
    base_dir: str | Path,
    require_signature: bool,
    public_key_path: str | Path | None = None,
) -> VerifiedRelease:
    manifest_file = Path(manifest_path)
    root = Path(base_dir).resolve()
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseVerificationError(f"cannot read manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ReleaseVerificationError("manifest root must be an object")
    version = manifest.get("version")
    files = manifest.get("files")
    if not isinstance(version, str) or not version:
        raise ReleaseVerificationError("manifest.version is required")
    if not isinstance(files, dict) or not files:
        raise ReleaseVerificationError("manifest.files must be a non-empty object")

    for raw_path, expected_hash in files.items():
        relative = _safe_relative_path(str(raw_path))
        candidate = (root / relative).resolve()
        if root != candidate and root not in candidate.parents:
            raise ReleaseVerificationError(f"manifest path escapes bundle: {raw_path}")
        if not candidate.is_file():
            raise ReleaseVerificationError(f"release file is missing: {raw_path}")
        if not isinstance(expected_hash, str) or sha256_file(candidate) != expected_hash.lower():
            raise ReleaseVerificationError(f"release file hash mismatch: {raw_path}")

    signed = isinstance(manifest.get("signature"), str) and bool(manifest.get("signature"))
    if signed:
        if public_key_path is None:
            raise ReleaseVerificationError("public_key_path is required for a signed release")
        _verify_signature(manifest, public_key_path)
    elif require_signature:
        raise ReleaseVerificationError("signed release is required by policy")

    return VerifiedRelease(version=version, manifest=manifest, signed=signed, base_dir=root)


class ReleaseManager:
    """Version snapshots and atomic current-release switch."""

    def __init__(self, state_dir: str | Path) -> None:
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def snapshot(self, paths: Iterable[str | Path], label: str = "manual") -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_label = "".join(ch for ch in label if ch.isalnum() or ch in "-_") or "manual"
        destination = self.state_dir / "backups" / f"{stamp}-{safe_label}"
        counter = 1
        while destination.exists():
            destination = self.state_dir / "backups" / f"{stamp}-{safe_label}-{counter}"
            counter += 1
        destination.mkdir(parents=True)
        entries = []
        for raw_path in paths:
            source = Path(raw_path).resolve()
            if not source.exists():
                raise FileNotFoundError(source)
            target = destination / source.name
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
            entries.append({"source": str(source), "name": source.name})
        (destination / "snapshot.json").write_text(
            json.dumps({"label": safe_label, "entries": entries}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return destination

    def activate(
        self,
        release_dir: str | Path,
        current_link: str | Path,
        healthcheck: Callable[[], bool],
        timeout_ms: int | None = None,
    ) -> None:
        target = Path(release_dir).resolve()
        if not target.is_dir():
            raise FileNotFoundError(target)
        current = Path(current_link)
        previous = current.resolve() if current.exists() else None
        temporary = current.with_name(f".{current.name}.new")
        if temporary.exists() or temporary.is_symlink():
            temporary.unlink()
        temporary.symlink_to(target, target_is_directory=True)
        os.replace(temporary, current)
        healthy = False
        if timeout_ms is None:
            try:
                healthy = bool(healthcheck())
            except Exception:
                healthy = False
        else:
            result: list[bool] = []
            worker = threading.Thread(
                target=lambda: result.append(bool(healthcheck())),
                name="release-healthcheck",
                daemon=True,
            )
            worker.start()
            worker.join(timeout=max(timeout_ms, 1) / 1000)
            healthy = bool(result and result[0])
        if healthy:
            return
        if previous is not None:
            restore = current.with_name(f".{current.name}.restore")
            if restore.exists() or restore.is_symlink():
                restore.unlink()
            restore.symlink_to(previous, target_is_directory=True)
            os.replace(restore, current)
        else:
            current.unlink(missing_ok=True)
        raise ReleaseVerificationError("release healthcheck failed; previous version restored")

    def rollback(self, current_link: str | Path, backup_dir: str | Path) -> None:
        target = Path(backup_dir).resolve()
        if not target.is_dir():
            raise FileNotFoundError(target)
        current = Path(current_link)
        temporary = current.with_name(f".{current.name}.rollback")
        if temporary.exists() or temporary.is_symlink():
            temporary.unlink()
        temporary.symlink_to(target, target_is_directory=True)
        os.replace(temporary, current)

    def manifest_payload(self, manifest: dict[str, Any]) -> bytes:
        return _canonical_manifest(copy.deepcopy(manifest))
