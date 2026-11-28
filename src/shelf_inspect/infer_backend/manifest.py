from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shelf_inspect.config import BackendConfig


class ModelManifestError(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelManifest:
    model_version: str
    format: str
    class_names: tuple[str, ...]
    input_shape: tuple[int, ...]
    sha256: str
    license: str | None
    quantization: str | None
    raw: dict[str, Any]


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_model_manifest(path: str | Path) -> ModelManifest:
    manifest_path = Path(path)
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelManifestError(f"cannot read model manifest {manifest_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ModelManifestError("model manifest root must be an object")
    version = raw.get("model_version")
    file_format = raw.get("format")
    class_names = raw.get("class_names")
    input_shape = raw.get("input_shape")
    digest = raw.get("sha256")
    if not isinstance(version, str) or not version:
        raise ModelManifestError("model manifest.model_version is required")
    if not isinstance(file_format, str) or not file_format:
        raise ModelManifestError("model manifest.format is required")
    if (
        not isinstance(class_names, list)
        or not class_names
        or not all(isinstance(name, str) and name for name in class_names)
    ):
        raise ModelManifestError("model manifest.class_names must be a non-empty string list")
    if (
        not isinstance(input_shape, list)
        or not input_shape
        or not all(isinstance(dim, int) and dim > 0 for dim in input_shape)
    ):
        raise ModelManifestError("model manifest.input_shape must contain positive integers")
    if not isinstance(digest, str) or len(digest) != 64:
        raise ModelManifestError("model manifest.sha256 must be a 64-character hex digest")
    return ModelManifest(
        model_version=version,
        format=file_format.lower(),
        class_names=tuple(class_names),
        input_shape=tuple(input_shape),
        sha256=digest.lower(),
        license=str(raw["license"]) if "license" in raw else None,
        quantization=str(raw["quantization"]) if "quantization" in raw else None,
        raw=raw,
    )


def _expected_format(backend_type: str) -> str:
    formats = {
        "onnx": "onnx",
        "rknn": "rknn",
        "cann": "om",
    }
    return formats.get(backend_type.lower(), backend_type.lower())


def _shape_dimensions(input_shape: tuple[int, ...]) -> tuple[int | None, int | None]:
    if len(input_shape) == 4:
        if input_shape[1] == 3:
            return input_shape[2], input_shape[3]
        if input_shape[3] == 3:
            return input_shape[1], input_shape[2]
    return None, None


def verify_model_manifest(config: BackendConfig) -> ModelManifest | None:
    strict = bool(config.options.get("strict_manifest", False))
    if not config.manifest_path:
        if strict:
            raise ModelManifestError("strict_manifest is enabled but manifest_path is empty")
        return None
    manifest = load_model_manifest(config.manifest_path)
    if manifest.model_version != config.model_version:
        raise ModelManifestError(
            f"manifest model_version {manifest.model_version!r} does not match "
            f"backend config {config.model_version!r}"
        )
    expected_format = _expected_format(config.backend_type)
    if manifest.format != expected_format:
        raise ModelManifestError(
            f"manifest format {manifest.format!r} does not match backend {config.backend_type!r}"
        )
    if manifest.class_names != config.class_names:
        raise ModelManifestError("manifest class_names do not match backend class_names")
    height, width = _shape_dimensions(manifest.input_shape)
    if height is None or width is None:
        raise ModelManifestError("manifest input_shape must be NCHW or NHWC")
    if (width, height) != (config.input.width, config.input.height):
        raise ModelManifestError(
            f"manifest input_shape {manifest.input_shape} does not match "
            f"configured {config.input.width}x{config.input.height}"
        )
    model_path = Path(config.model_path)
    if not model_path.is_file():
        raise ModelManifestError(f"model artifact is missing: {model_path}")
    if sha256_file(model_path) != manifest.sha256:
        raise ModelManifestError("model artifact SHA256 does not match manifest")
    return manifest
