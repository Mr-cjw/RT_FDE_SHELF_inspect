from __future__ import annotations

from collections.abc import Iterable

from shelf_inspect.config import CameraConfig, RoiConfig
from shelf_inspect.models import Detection, RoiObservation, RoiStatus


def point_in_polygon(x: float, y: float, polygon: tuple[tuple[float, float], ...]) -> bool:
    """Ray casting test for normalized polygon coordinates."""
    inside = False
    j = len(polygon) - 1
    for i, (xi, yi) in enumerate(polygon):
        xj, yj = polygon[j]
        crosses = (yi > y) != (yj > y)
        if crosses:
            denominator = yj - yi
            if denominator == 0:
                j = i
                continue
            x_intersection = (xj - xi) * (y - yi) / denominator + xi
            if x < x_intersection:
                inside = not inside
        j = i
    return inside


class RoiEvaluator:
    """Convert backend-neutral detections into per-ROI observations.

    This evaluator intentionally uses a center-point match and shelf-level
    presence policy. It is a deterministic MVP contract, not a planogram
    compliance engine.
    """

    def __init__(
        self,
        product_labels: tuple[str, ...] = ("product",),
        empty_labels: tuple[str, ...] = ("empty_slot",),
        confidence_threshold: float = 0.35,
    ) -> None:
        self.product_labels = set(product_labels)
        self.empty_labels = set(empty_labels)
        self.confidence_threshold = confidence_threshold

    def _in_roi(self, detection: Detection, roi: RoiConfig) -> bool:
        x1, y1, x2, y2 = detection.bbox
        return point_in_polygon((x1 + x2) / 2.0, (y1 + y2) / 2.0, roi.polygon)

    def evaluate(
        self,
        camera: CameraConfig,
        detections: Iterable[Detection],
        timestamp_ms: int,
    ) -> list[RoiObservation]:
        usable = [detection for detection in detections if detection.confidence >= self.confidence_threshold]
        observations: list[RoiObservation] = []
        for roi in camera.rois:
            roi_detections = [detection for detection in usable if self._in_roi(detection, roi)]
            products = [
                detection for detection in roi_detections if detection.class_name in self.product_labels
            ]
            empty_slots = [
                detection for detection in roi_detections if detection.class_name in self.empty_labels
            ]
            if products:
                best = max(products, key=lambda detection: detection.confidence)
                observations.append(
                    RoiObservation(
                        camera_id=camera.id,
                        roi_id=roi.id,
                        timestamp_ms=timestamp_ms,
                        status=RoiStatus.OCCUPIED,
                        confidence=best.confidence,
                        evidence={"matched": "product", "detections": len(roi_detections)},
                    )
                )
            elif empty_slots:
                best = max(empty_slots, key=lambda detection: detection.confidence)
                observations.append(
                    RoiObservation(
                        camera_id=camera.id,
                        roi_id=roi.id,
                        timestamp_ms=timestamp_ms,
                        status=RoiStatus.EMPTY,
                        confidence=best.confidence,
                        evidence={"matched": "empty_slot", "detections": len(roi_detections)},
                    )
                )
            else:
                observations.append(
                    RoiObservation(
                        camera_id=camera.id,
                        roi_id=roi.id,
                        timestamp_ms=timestamp_ms,
                        status=RoiStatus.UNKNOWN,
                        confidence=0.0,
                        evidence={"reason": "no_usable_detection", "detections": len(roi_detections)},
                    )
                )
        return observations
