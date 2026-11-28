from __future__ import annotations

from typing import Any

from shelf_inspect.models import Detection, Frame

from .base import BaseInfer


class MockBackend(BaseInfer):
    """Deterministic backend for tests and offline demos.

    Frame metadata may contain a ``detections`` list. Each item is either a
    Detection or a dict with class_name, confidence and bbox. For image-only
    sources such as RTSP, test configurations may provide the same structure
    through ``options.synthetic_detections``.
    """

    def __init__(
        self,
        metadata,
        class_names: tuple[str, ...],
        options: dict[str, Any] | None = None,
        **_: object,
    ) -> None:
        super().__init__(metadata)
        self.class_names = class_names
        self.options = options or {}
        self.call_count = 0

    def load_model(self) -> None:
        return None

    def infer(self, frame: Frame) -> list[Detection]:
        self.call_count += 1
        raw_detections = frame.meta.get("detections")
        if raw_detections is None and frame.image is not None:
            raw_detections = self.options.get("synthetic_detections", [])
        detections: list[Detection] = []
        for raw in raw_detections or []:
            if isinstance(raw, Detection):
                detection = raw
            else:
                detection = Detection(
                    class_name=str(raw["class_name"]),
                    confidence=float(raw["confidence"]),
                    bbox=tuple(float(v) for v in raw["bbox"]),
                )
            if detection.class_name not in self.class_names:
                raise ValueError(f"unknown class from backend: {detection.class_name}")
            detections.append(detection)
        return detections

    def release(self) -> None:
        return None
