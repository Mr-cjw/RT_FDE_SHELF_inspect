from __future__ import annotations

from shelf_inspect.config import BackendConfig

from .base import BackendUnavailable, BaseInfer, ModelMetadata


def get_engine(config: BackendConfig) -> BaseInfer:
    metadata = ModelMetadata(
        backend=config.backend_type,
        model_path=config.model_path,
        model_version=config.model_version,
        device_id=config.device_id,
    )
    backend_type = config.backend_type.lower()
    if backend_type == "mock":
        from .mock import MockBackend

        return MockBackend(
            metadata,
            class_names=config.class_names,
            options=config.options,
        )
    if backend_type == "onnx":
        from .onnx import OnnxBackend

        return OnnxBackend(metadata, config)
    if backend_type == "rknn":
        from .rknn import RknnBackend

        return RknnBackend(metadata, config)
    if backend_type == "cann":
        from .cann import CannBackend

        return CannBackend(metadata, config)
    raise BackendUnavailable(
        f"unsupported backend_type={config.backend_type!r}; expected mock, onnx, rknn or cann"
    )
