from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from shelf_inspect.config import load_config_bundle
from shelf_inspect.config_reload import hot_reload_error
from shelf_inspect.detector.pipeline import InspectionPipeline
from shelf_inspect.storage.screenshots import ScreenshotManager
from shelf_inspect.storage.sqlite_store import SqliteStore


def test_alarm_and_scheduler_changes_are_hot_reloadable(config_dir: Path) -> None:
    current = load_config_bundle(config_dir)
    new_defaults = replace(current.alarm.defaults, confirm_ms=1234)
    new_scheduler = replace(current.scheduler, resource_probe_interval_ms=2000)
    candidate = replace(
        current,
        config_hash="candidate",
        alarm=replace(current.alarm, defaults=new_defaults),
        scheduler=new_scheduler,
    )
    assert hot_reload_error(current, candidate) is None


def test_camera_queue_and_backend_changes_require_restart(config_dir: Path) -> None:
    current = load_config_bundle(config_dir)
    camera_candidate = replace(
        current,
        config_hash="camera",
        scheduler=replace(current.scheduler, camera_queue_size=3),
    )
    assert "camera_queue_size" in (hot_reload_error(current, camera_candidate) or "")
    backend_candidate = replace(
        current,
        config_hash="backend",
        backend=replace(current.backend, model_version="new-model"),
    )
    assert "backend/model" in (hot_reload_error(current, backend_candidate) or "")


def test_pipeline_reconfigure_updates_alarm_policy(config_dir: Path, tmp_path: Path) -> None:
    current = load_config_bundle(config_dir)
    camera = current.cameras[0]
    roi = camera.rois[1]
    new_defaults = replace(current.alarm.defaults, confirm_ms=1234)
    candidate = replace(
        current,
        config_hash="candidate",
        alarm=replace(current.alarm, defaults=new_defaults),
    )
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    try:
        pipeline = InspectionPipeline(
            current,
            store,
            screenshot_manager=ScreenshotManager(tmp_path, encoder=lambda _i, _q: b"jpg"),
        )
        assert pipeline.machines[(camera.id, roi.id)].policy.confirm_ms != 1234
        pipeline.reconfigure(candidate)
        assert pipeline.machines[(camera.id, roi.id)].policy.confirm_ms == 1234
        assert pipeline.bundle.config_hash == "candidate"
    finally:
        store.close()
