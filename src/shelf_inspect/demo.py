from __future__ import annotations

import tempfile
from pathlib import Path

from shelf_inspect.config import ConfigBundle
from shelf_inspect.detector.pipeline import InspectionPipeline
from shelf_inspect.models import RoiObservation, RoiStatus
from shelf_inspect.storage.sqlite_store import SqliteStore

DEMO_STEPS = (
    (0, RoiStatus.OCCUPIED),
    (1000, RoiStatus.OCCUPIED),
    (2000, RoiStatus.EMPTY),
    (3000, RoiStatus.OCCUPIED),
    (4000, RoiStatus.OCCUPIED),
    (5000, RoiStatus.EMPTY),
    (6000, RoiStatus.EMPTY),
    (7000, RoiStatus.EMPTY),
    (9000, RoiStatus.EMPTY),
    (10000, RoiStatus.EMPTY),
    (11000, RoiStatus.OCCUPIED),
    (12000, RoiStatus.OCCUPIED),
    (14000, RoiStatus.OCCUPIED),
)


def run_demo(bundle: ConfigBundle, keep_data: bool = False) -> dict:
    camera = bundle.cameras[0]
    roi = camera.rois[0]
    data_dir = Path(bundle.app.data_dir) if keep_data else Path(tempfile.mkdtemp(prefix="shelf-demo-"))
    data_dir.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(data_dir / "shelf-demo.sqlite3")
    try:
        pipeline = InspectionPipeline(bundle, store)
        events = []
        for timestamp_ms, status in DEMO_STEPS:
            observation = RoiObservation(
                camera_id=camera.id,
                roi_id=roi.id,
                timestamp_ms=timestamp_ms,
                status=status,
                confidence=0.9,
                evidence={"source": "demo_scenario"},
            )
            events.extend(pipeline.process_observations([observation]))
        return {
            "site_id": bundle.app.site_id,
            "camera_id": camera.id,
            "roi_id": roi.id,
            "database": str(store.path),
            "events": [event.payload(bundle.app.site_id) for event in events],
            "incidents": store.list_incidents(),
            "store": store.health(),
            "note": "short empty gap did not alarm; sustained empty opened one incident; sustained occupancy resolved it",
        }
    finally:
        store.close()
