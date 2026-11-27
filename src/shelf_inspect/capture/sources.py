from __future__ import annotations

import time
from typing import Protocol

from shelf_inspect.config import CameraConfig
from shelf_inspect.models import Detection, Frame


class CameraSource(Protocol):
    camera_id: str

    def read(self) -> Frame | None: ...

    def close(self) -> None: ...


class MockCameraSource:
    """Deterministic source that exercises the full frame-to-alarm path."""

    def __init__(self, camera: CameraConfig, start_ms: int | None = None) -> None:
        self.camera = camera
        self.camera_id = camera.id
        self.start_ms = int(time.time() * 1000) if start_ms is None else start_ms
        self.index = 0
        self.cycle_ms = 36000

    def _roi_detection(self, roi_index: int, status: str) -> Detection:
        rois = self.camera.rois
        roi = rois[roi_index % len(rois)]
        xs = [point[0] for point in roi.polygon]
        ys = [point[1] for point in roi.polygon]
        x1, x2 = min(xs), max(xs)
        y1, y2 = min(ys), max(ys)
        width = (x2 - x1) * 0.45
        height = (y2 - y1) * 0.35
        cx = (x1 + x2) / 2
        cy = (y1 + y2) / 2
        bbox = (cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
        return Detection(
            class_name="empty_slot" if status == "empty" else "product",
            confidence=0.9,
            bbox=bbox,
        )

    def _status_for(self, elapsed_ms: int) -> str:
        phase = elapsed_ms % self.cycle_ms
        if 12000 <= phase < 14500:
            return "empty"
        if 20000 <= phase < 26000:
            return "empty"
        return "product"

    def read(self) -> Frame | None:
        timestamp_ms = int(time.time() * 1000)
        elapsed = (timestamp_ms - self.start_ms) % self.cycle_ms
        status = self._status_for(elapsed)
        detections = [self._roi_detection(index, status) for index in range(len(self.camera.rois))]
        frame = Frame(
            camera_id=self.camera_id,
            index=self.index,
            timestamp_ms=timestamp_ms,
            meta={"detections": detections, "mock_status": status},
        )
        self.index += 1
        return frame

    def close(self) -> None:
        return None


class OpenCvCameraSource:
    """RTSP/USB adapter using OpenCV as an optional dependency."""

    def __init__(self, camera: CameraConfig) -> None:
        try:
            import cv2
        except ImportError as exc:
            raise RuntimeError("RTSP/USB capture requires opencv-python-headless") from exc
        self.cv2 = cv2
        self.camera = camera
        self.camera_id = camera.id
        source: int | str
        if camera.source.type == "usb":
            raw = camera.source.uri.rsplit("/", 1)[-1]
            source = int(raw) if raw.isdigit() else camera.source.uri
        else:
            source = camera.source.uri
        self.capture = cv2.VideoCapture(source)
        if not self.capture.isOpened():
            raise RuntimeError(f"cannot open camera {camera.id}: {camera.source.uri}")
        self.index = 0

    def read(self) -> Frame | None:
        ok, image = self.capture.read()
        if not ok:
            return None
        frame = Frame(
            camera_id=self.camera_id,
            index=self.index,
            timestamp_ms=int(time.time() * 1000),
            image=image,
        )
        self.index += 1
        return frame

    def close(self) -> None:
        self.capture.release()


def create_source(camera: CameraConfig) -> CameraSource:
    if camera.source.type == "mock":
        return MockCameraSource(camera)
    return OpenCvCameraSource(camera)
