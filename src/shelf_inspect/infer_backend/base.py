from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from shelf_inspect.models import Detection, Frame


class BackendUnavailable(RuntimeError):
    """The configured backend cannot run in this environment."""


@dataclass(frozen=True)
class ModelMetadata:
    backend: str
    model_path: str
    model_version: str
    device_id: str


class BaseInfer(ABC):
    """Vendor-neutral inference boundary."""

    def __init__(self, metadata: ModelMetadata) -> None:
        self.metadata = metadata

    @abstractmethod
    def load_model(self) -> None:
        """Load the model and initialize the device runtime."""

    @abstractmethod
    def infer(self, frame: Frame) -> list[Detection]:
        """Run inference and return normalized, backend-neutral detections."""

    def health_check(self) -> bool:
        return True

    @abstractmethod
    def release(self) -> None:
        """Release device memory and runtime resources."""

    def __enter__(self) -> BaseInfer:
        self.load_model()
        return self

    def __exit__(self, *_: object) -> None:
        self.release()
