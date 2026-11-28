from __future__ import annotations

import importlib

from shelf_inspect.config import BackendConfig
from shelf_inspect.models import Detection, Frame

from .base import BackendUnavailable, BaseInfer
from .manifest import verify_model_manifest


class CannBackend(BaseInfer):
    """CANN adapter boundary.

    CANN OM execution is vendor- and model-specific. This project does not
    pretend a generic Python API is sufficient. An integration partner must
    provide an adapter module exposing ``create_backend(config) -> BaseInfer``.
    """

    def __init__(self, metadata, config: BackendConfig) -> None:
        super().__init__(metadata)
        self.config = config
        self.delegate = None

    def load_model(self) -> None:
        verify_model_manifest(self.config)
        module_name = str(self.config.options.get("adapter_module", "")).strip()
        if not module_name:
            raise BackendUnavailable(
                "CANN adapter_module is not configured; provide a target-specific adapter"
            )
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            raise BackendUnavailable(f"cannot import CANN adapter: {module_name}") from exc
        factory = getattr(module, "create_backend", None)
        if factory is None:
            raise BackendUnavailable(
                f"CANN adapter {module_name} must expose create_backend(config)"
            )
        self.delegate = factory(self.config)
        self.delegate.load_model()

    def infer(self, frame: Frame) -> list[Detection]:
        if self.delegate is None:
            raise RuntimeError("load_model() must be called before infer()")
        return self.delegate.infer(frame)

    def health_check(self) -> bool:
        if self.delegate is None:
            return False
        return self.delegate.health_check()

    def release(self) -> None:
        if self.delegate is not None:
            self.delegate.release()
            self.delegate = None
