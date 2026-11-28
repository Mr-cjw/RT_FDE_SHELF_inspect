from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from shelf_inspect.config import CameraConfig
from shelf_inspect.models import Detection, Frame


class CameraSource(Protocol):
    camera_id: str

    def read(self) -> Frame | None: ...

    def close(self) -> None: ...

    def health(self) -> dict[str, Any]: ...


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

    def health(self) -> dict[str, Any]:
        return {
            "connected": True,
            "source_type": "mock",
            "frames": self.index,
            "reconnects": 0,
            "last_error": None,
        }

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
            self.capture.release()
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

    def health(self) -> dict[str, Any]:
        return {
            "connected": bool(self.capture.isOpened()),
            "source_type": self.camera.source.type,
            "frames": self.index,
            "reconnects": 0,
            "last_error": None,
        }

    def close(self) -> None:
        self.capture.release()


RawSourceFactory = Callable[[CameraConfig], CameraSource]


class ReconnectingCameraSource:
    """Retry RTSP/USB sources without blocking the inspection loop."""

    def __init__(
        self,
        camera: CameraConfig,
        factory: RawSourceFactory | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self.camera = camera
        self.camera_id = camera.id
        self.factory = factory or _create_raw_source
        self.monotonic = monotonic
        self.wall_clock_ms = wall_clock_ms
        self.source: CameraSource | None = None
        self.last_error: str | None = None
        self.next_attempt_at = 0.0
        self.consecutive_failures = 0
        self.reconnects = 0
        self.frames = 0
        self.last_frame_at_ms: int | None = None

    def _mark_disconnected(self, error: str) -> None:
        self.last_error = error
        self.consecutive_failures += 1
        delay_s = max(self.camera.source.reconnect_delay_ms, 100) / 1000
        self.next_attempt_at = self.monotonic() + delay_s
        self.reconnects += 1
        if self.source is not None:
            try:
                self.source.close()
            finally:
                self.source = None

    def _ensure_source(self) -> bool:
        if self.source is not None:
            return True
        now = self.monotonic()
        if now < self.next_attempt_at:
            return False
        try:
            self.source = self.factory(self.camera)
        except Exception as exc:
            self._mark_disconnected(str(exc))
            return False
        self.last_error = None
        self.consecutive_failures = 0
        return True

    def read(self) -> Frame | None:
        if not self._ensure_source():
            return None
        assert self.source is not None
        try:
            frame = self.source.read()
        except Exception as exc:
            self._mark_disconnected(str(exc))
            return None
        if frame is None:
            self._mark_disconnected("camera returned no frame")
            return None
        self.frames += 1
        self.last_frame_at_ms = self.wall_clock_ms()
        self.last_error = None
        self.consecutive_failures = 0
        return frame

    def health(self) -> dict[str, Any]:
        connected = self.source is not None
        return {
            "connected": connected,
            "source_type": self.camera.source.type,
            "frames": self.frames,
            "reconnects": self.reconnects,
            "consecutive_failures": self.consecutive_failures,
            "last_error": self.last_error,
            "last_frame_at_ms": self.last_frame_at_ms,
            "next_attempt_in_ms": (
                max(0, int((self.next_attempt_at - self.monotonic()) * 1000))
                if not connected
                else 0
            ),
        }

    def close(self) -> None:
        if self.source is not None:
            self.source.close()
            self.source = None


def _create_raw_source(camera: CameraConfig) -> CameraSource:
    if camera.source.type == "mock":
        return MockCameraSource(camera)
    return OpenCvCameraSource(camera)


def create_source(camera: CameraConfig) -> CameraSource:
    if camera.source.type == "mock":
        return MockCameraSource(camera)
    return ReconnectingCameraSource(camera, factory=_create_raw_source)
