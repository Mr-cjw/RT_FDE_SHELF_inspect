from __future__ import annotations

import socket
from dataclasses import replace
from pathlib import Path

from shelf_inspect.config import load_config_bundle
from shelf_inspect.runtime import run_service
from shelf_inspect.storage.sqlite_store import SqliteStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_multi_camera_runtime_starts_and_stops_cleanly(config_dir: Path, tmp_path: Path) -> None:
    bundle = load_config_bundle(config_dir)
    original = bundle.cameras[0]
    camera_a = replace(original, id="cam-a", rois=tuple(replace(roi, camera_id="cam-a") for roi in original.rois))
    camera_b = replace(original, id="cam-b", rois=tuple(replace(roi, camera_id="cam-b") for roi in original.rois))
    bundle = replace(
        bundle,
        app=replace(
            bundle.app,
            data_dir=tmp_path,
            api=replace(bundle.app.api, port=_free_port()),
        ),
        cameras=(camera_a, camera_b),
    )
    assert run_service(bundle, duration_sec=1.0) == 0
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    try:
        assert store.health()["schema_version"] == 2
    finally:
        store.close()
