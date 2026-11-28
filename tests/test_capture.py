from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from shelf_inspect.capture.sources import ReconnectingCameraSource, create_source
from shelf_inspect.config import load_config_bundle
from shelf_inspect.models import Frame


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeSource:
    def __init__(self, camera_id: str, responses: list[Frame | None]) -> None:
        self.camera_id = camera_id
        self.responses = responses
        self.closed = False
        self.frames = 0

    def read(self) -> Frame | None:
        if not self.responses:
            return None
        response = self.responses.pop(0)
        if response is not None:
            self.frames += 1
        return response

    def close(self) -> None:
        self.closed = True

    def health(self) -> dict:
        return {"connected": not self.closed, "frames": self.frames}


def test_reconnecting_source_retries_open_after_backoff(config_dir: Path) -> None:
    camera = load_config_bundle(config_dir).cameras[0]
    clock = FakeClock()
    source = FakeSource(camera.id, [Frame(camera.id, 0, 1000)])
    attempts = 0

    def factory(_camera):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("rtsp unavailable")
        return source

    reconnecting = ReconnectingCameraSource(camera, factory=factory, monotonic=clock)
    assert reconnecting.read() is None
    assert reconnecting.read() is None
    assert attempts == 1
    clock.advance(camera.source.reconnect_delay_ms / 1000 + 0.01)
    frame = reconnecting.read()
    assert frame is not None
    assert frame.camera_id == camera.id
    assert reconnecting.health()["connected"] is True
    assert reconnecting.health()["reconnects"] == 1


def test_reconnecting_source_recovers_from_read_failure(config_dir: Path) -> None:
    camera = load_config_bundle(config_dir).cameras[0]
    clock = FakeClock()
    source = FakeSource(camera.id, [None, Frame(camera.id, 1, 2000)])
    reconnecting = ReconnectingCameraSource(camera, factory=lambda _camera: source, monotonic=clock)
    assert reconnecting.read() is None
    assert reconnecting.health()["connected"] is False
    clock.advance(camera.source.reconnect_delay_ms / 1000 + 0.01)
    frame = reconnecting.read()
    assert frame is not None
    assert reconnecting.health()["last_error"] is None


def test_opencv_file_source_and_reconnect_wrapper(config_dir: Path, tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    video_path = tmp_path / "sample.avi"
    writer = cv2.VideoWriter(
        str(video_path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        5.0,
        (32, 32),
    )
    if not writer.isOpened():
        writer.release()
        pytest.skip("OpenCV MJPG writer is unavailable")
    for _ in range(3):
        writer.write(np.zeros((32, 32, 3), dtype=np.uint8))
    writer.release()

    bundle = load_config_bundle(config_dir)
    camera = replace(
        bundle.cameras[0],
        source=replace(bundle.cameras[0].source, type="file", uri=str(video_path)),
    )
    source = create_source(camera)
    try:
        frame = source.read()
        assert frame is not None
        assert frame.image.shape[:2] == (32, 32)
    finally:
        source.close()
