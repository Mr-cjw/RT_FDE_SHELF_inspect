from __future__ import annotations

from shelf_inspect.models import Detection, Frame

from .base import BaseInfer


class MockBackend(BaseInfer):
    """Deterministic backend for tests and offline demos.

    Frame metadata may contain a ``detections`` list. Each item is either a
    Detection or a dict with class_name, confidence and bbox.
    """

    def __init__(self, metadata, class_names: tuple[str, ...], **_: object) -> None:
        super().__init__(metadata)
        self.class_names = class_names
        self.call_count = 0

    def load_model(self) -> None:
        return None

    def infer(self, frame: Frame) -> list[Detection]:
        self.call_count += 1
        raw_detections = frame.meta.get("detections", [])
        detections: list[Detection] = []
        for raw in raw_detections:
            if isinstance(raw, Detection):
                detections.append(raw)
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
