from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from shelf_inspect.config import load_config_bundle
from shelf_inspect.infer_backend.manifest import (
    ModelManifestError,
    sha256_file,
    verify_model_manifest,
)


def write_manifest(path: Path, model: Path, **overrides) -> None:
    data = {
        "model_version": "fixture-1",
        "format": "onnx",
        "class_names": ["product", "empty_slot"],
        "input_shape": [1, 3, 640, 640],
        "sha256": sha256_file(model),
        "license": "test-only",
        "quantization": "fp32",
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_manifest_matches_backend_and_artifact(config_dir: Path, tmp_path: Path) -> None:
    model = tmp_path / "fixture.onnx"
    model.write_bytes(b"fake-onnx")
    manifest = tmp_path / "manifest.json"
    write_manifest(manifest, model)
    bundle = load_config_bundle(config_dir)
    backend = replace(
        bundle.backend,
        backend_type="onnx",
        model_path=str(model),
        manifest_path=str(manifest),
        model_version="fixture-1",
        options={"strict_manifest": True},
    )
    verified = verify_model_manifest(backend)
    assert verified is not None
    assert verified.model_version == "fixture-1"
    assert verified.license == "test-only"


def test_manifest_hash_mismatch_is_rejected(config_dir: Path, tmp_path: Path) -> None:
    model = tmp_path / "fixture.onnx"
    model.write_bytes(b"fake-onnx")
    manifest = tmp_path / "manifest.json"
    write_manifest(manifest, model, sha256="0" * 64)
    bundle = load_config_bundle(config_dir)
    backend = replace(
        bundle.backend,
        backend_type="onnx",
        model_path=str(model),
        manifest_path=str(manifest),
        model_version="fixture-1",
    )
    with pytest.raises(ModelManifestError, match="SHA256"):
        verify_model_manifest(backend)


def test_strict_manifest_requires_manifest_path(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    backend = replace(
        bundle.backend,
        manifest_path="",
        options={"strict_manifest": True},
    )
    with pytest.raises(ModelManifestError, match="manifest_path"):
        verify_model_manifest(backend)
