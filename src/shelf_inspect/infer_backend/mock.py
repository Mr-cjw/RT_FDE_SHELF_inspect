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
        self.synthetic_cycle: tuple[tuple[int, list[Any]], ...] = ()
        raw_cycle = self.options.get("synthetic_cycle")
        if raw_cycle is not None:
            if not isinstance(raw_cycle, list):
                raise ValueError("synthetic_cycle must be a list")
            phases: list[tuple[int, list[Any]]] = []
            for raw_phase in raw_cycle:
                if not isinstance(raw_phase, dict):
                    raise ValueError("synthetic_cycle phases must be objects")
                duration_ms = int(raw_phase.get("duration_ms", 0))
                detections = raw_phase.get("detections")
                if duration_ms <= 0 or not isinstance(detections, list):
                    raise ValueError(
                        "synthetic_cycle phases require positive duration_ms and detections"
                    )
                phases.append((duration_ms, detections))
            if not phases:
                raise ValueError("synthetic_cycle must contain at least one phase")
            self.synthetic_cycle = tuple(phases)

    def _synthetic_detections(self, timestamp_ms: int) -> list[Any]:
        if not self.synthetic_cycle:
            return list(self.options.get("synthetic_detections", []))
        period_ms = sum(duration for duration, _ in self.synthetic_cycle)
        offset_ms = timestamp_ms % period_ms
        for duration_ms, detections in self.synthetic_cycle:
            if offset_ms < duration_ms:
                return detections
            offset_ms -= duration_ms
        return []

    def _raw_detections(self, frame: Frame) -> list[Any]:
        if "detections" in frame.meta:
            return list(frame.meta.get("detections") or [])
        if frame.image is None:
            return []
        return self._synthetic_detections(frame.timestamp_ms)

    def load_model(self) -> None:
        return None

    def infer(self, frame: Frame) -> list[Detection]:
        self.call_count += 1
        detections: list[Detection] = []
        for raw in self._raw_detections(frame):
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
