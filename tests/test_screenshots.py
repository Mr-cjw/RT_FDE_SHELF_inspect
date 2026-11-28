from __future__ import annotations

from pathlib import Path

import pytest

from shelf_inspect.config import load_config_bundle
from shelf_inspect.detector.pipeline import InspectionPipeline
from shelf_inspect.models import RoiObservation, RoiStatus
from shelf_inspect.storage.screenshots import ScreenshotManager
from shelf_inspect.storage.sqlite_store import SqliteStore


def test_screenshot_manager_persists_and_registers_image(tmp_path: Path) -> None:
    manager = ScreenshotManager(tmp_path, encoder=lambda _image, _quality: b"jpeg-bytes")
    asset = manager.capture(
        image_id="event-1",
        image=object(),
        camera_id="cam-01",
        roi_id="roi-a1",
        timestamp_ms=1_700_000_000_000,
    )
    assert Path(asset.path).read_bytes() == b"jpeg-bytes"
    assert asset.size_bytes == len(b"jpeg-bytes")
    assert len(asset.sha256) == 64


def test_pipeline_attaches_screenshot_to_alert(config_dir: Path, tmp_path: Path) -> None:
    bundle = load_config_bundle(config_dir)
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    manager = ScreenshotManager(tmp_path, encoder=lambda _image, _quality: b"jpeg-bytes")
    try:
        pipeline = InspectionPipeline(bundle, store, screenshot_manager=manager)
        camera = bundle.cameras[0]
        roi = camera.rois[0]
        events = []
        for timestamp in (0, 1000, 3000, 4000):
            events.extend(
                pipeline.process_observations(
                    [
                        RoiObservation(
                            camera_id=camera.id,
                            roi_id=roi.id,
                            timestamp_ms=timestamp,
                            status=RoiStatus.EMPTY,
                            confidence=0.9,
                        )
                    ],
                    frame_image=object(),
                )
            )
        assert len(events) == 1
        screenshot = events[0].evidence["screenshot"]
        assert Path(screenshot["path"]).is_file()
        assert store.health()["images"] == 1
        incident = store.list_incidents()[0]
        assert incident["payload"]["evidence"]["screenshot"]["sha256"] == screenshot["sha256"]
    finally:
        store.close()


def test_default_encoder_writes_jpeg(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    manager = ScreenshotManager(tmp_path)
    image = np.zeros((16, 16, 3), dtype=np.uint8)
    asset = manager.capture("event-jpeg", image, "cam", "roi", 1_700_000_000_000)
    assert Path(asset.path).read_bytes().startswith(b"\xff\xd8")
