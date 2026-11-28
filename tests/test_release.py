from __future__ import annotations

import json
from pathlib import Path

import pytest

from shelf_inspect.ops_agent.release import (
    ReleaseManager,
    ReleaseVerificationError,
    sha256_file,
    verify_manifest,
)


def test_manifest_verification_and_path_traversal(tmp_path: Path) -> None:
    release = tmp_path / "release"
    release.mkdir()
    artifact = release / "model.bin"
    artifact.write_bytes(b"model")
    manifest = {
        "version": "0.1.0",
        "files": {"model.bin": sha256_file(artifact)},
    }
    manifest_path = release / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    verified = verify_manifest(manifest_path, release, require_signature=False)
    assert verified.version == "0.1.0"
    assert not verified.signed

    bad = {"version": "bad", "files": {"../outside": "0" * 64}}
    manifest_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ReleaseVerificationError, match="unsafe"):
        verify_manifest(manifest_path, release, require_signature=False)


def test_unsigned_release_rejected_by_policy(tmp_path: Path) -> None:
    release = tmp_path / "release"
    release.mkdir()
    (release / "config.json").write_text("{}", encoding="utf-8")
    manifest = {"version": "0.1.0", "files": {"config.json": sha256_file(release / "config.json")}}
    path = release / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ReleaseVerificationError, match="signed"):
        verify_manifest(path, release, require_signature=True)


def test_snapshot_and_atomic_health_rollback(tmp_path: Path) -> None:
    manager = ReleaseManager(tmp_path / "ops")
    source = tmp_path / "config"
    source.mkdir()
    (source / "config.json").write_text("{}", encoding="utf-8")
    snapshot = manager.snapshot([source], label="v1")
    assert (snapshot / "config" / "config.json").is_file()

    release_v2 = tmp_path / "release-v2"
    release_v2.mkdir()
    current = tmp_path / "current"
    current.symlink_to(release_v2, target_is_directory=True)
    release_v3 = tmp_path / "release-v3"
    release_v3.mkdir()
    with pytest.raises(ReleaseVerificationError, match="healthcheck"):
        manager.activate(release_v3, current, healthcheck=lambda: False)
    assert current.resolve() == release_v2.resolve()

    manager.activate(release_v3, current, healthcheck=lambda: True)
    assert current.resolve() == release_v3.resolve()


def test_ed25519_signed_manifest(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    release = tmp_path / "signed-release"
    release.mkdir()
    artifact = release / "model.bin"
    artifact.write_bytes(b"signed model")
    manifest = {"version": "1.0.0", "files": {"model.bin": sha256_file(artifact)}}
    unsigned = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    private_key = Ed25519PrivateKey.generate()
    manifest["signature"] = base64.b64encode(private_key.sign(unsigned)).decode()
    manifest_path = release / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    public_path = tmp_path / "public.pem"
    public_path.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    verified = verify_manifest(
        manifest_path,
        release,
        require_signature=True,
        public_key_path=public_path,
    )
    assert verified.signed


def test_build_signed_manifest_round_trip(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from shelf_inspect.ops_agent.release import build_signed_manifest

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "config.json").write_text("{}", encoding="utf-8")
    (bundle / "weights").mkdir()
    (bundle / "weights" / "model.onnx").write_bytes(b"model")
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
    manifest_path = build_signed_manifest(bundle, "2.0.0", private_path)
    verified = verify_manifest(
        manifest_path,
        bundle,
        require_signature=True,
        public_key_path=public_path,
    )
    assert verified.version == "2.0.0"
    assert verified.signed is True
    assert "weights/model.onnx" in verified.manifest["files"]
    (bundle / "weights" / "model.onnx").write_bytes(b"tampered")
    with pytest.raises(ReleaseVerificationError, match="hash mismatch"):
        verify_manifest(
            manifest_path,
            bundle,
            require_signature=True,
            public_key_path=public_path,
        )
