from __future__ import annotations

from pathlib import Path

import pytest

from shelf_inspect.config import load_config_bundle
from shelf_inspect.infer_backend.base import BackendUnavailable, ModelMetadata
from shelf_inspect.infer_backend.factory import get_engine
from shelf_inspect.infer_backend.mock import MockBackend
from shelf_inspect.models import AlarmEvent, AlarmEventType, Detection, Frame
from shelf_inspect.mqtt_client.sender import OutboxWorker
from shelf_inspect.storage.sqlite_store import SqliteStore


def test_mock_backend_contract(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    backend = get_engine(bundle.backend)
    backend.load_model()
    detections = backend.infer(
        Frame(
            camera_id="cam",
            index=0,
            timestamp_ms=0,
            meta={"detections": [{"class_name": "product", "confidence": 0.8, "bbox": [0.1, 0.2, 0.3, 0.4]}]},
        )
    )
    assert len(detections) == 1
    assert isinstance(detections[0], Detection)
    backend.release()


def test_mock_backend_supports_synthetic_image_detections() -> None:
    backend = MockBackend(
        ModelMetadata(
            backend="mock",
            model_path="",
            model_version="synthetic-rtsp-test",
            device_id="cpu",
        ),
        class_names=("product", "empty_slot"),
        options={
            "synthetic_detections": [
                {"class_name": "empty_slot", "confidence": 0.95, "bbox": [0.1, 0.2, 0.4, 0.7]}
            ]
        },
    )
    detections = backend.infer(Frame("cam", 0, 1000, image=object()))
    assert len(detections) == 1
    assert detections[0].class_name == "empty_slot"
    assert detections[0].confidence == pytest.approx(0.95)


def test_mock_backend_supports_synthetic_detection_cycle() -> None:
    backend = MockBackend(
        ModelMetadata("mock", "", "synthetic-cycle", "cpu"),
        class_names=("product", "empty_slot"),
        options={
            "synthetic_cycle": [
                {
                    "duration_ms": 1000,
                    "detections": [
                        {"class_name": "product", "confidence": 0.9, "bbox": [0.1, 0.2, 0.4, 0.7]}
                    ],
                },
                {
                    "duration_ms": 1000,
                    "detections": [
                        {
                            "class_name": "empty_slot",
                            "confidence": 0.9,
                            "bbox": [0.1, 0.2, 0.4, 0.7],
                        }
                    ],
                },
            ]
        },
    )
    occupied = backend.infer(Frame("cam", 0, 500, image=object()))
    empty = backend.infer(Frame("cam", 1, 1500, image=object()))
    assert occupied[0].class_name == "product"
    assert empty[0].class_name == "empty_slot"


def test_unknown_backend_is_rejected(config_dir: Path, monkeypatch) -> None:
    bundle = load_config_bundle(config_dir)
    object.__setattr__(bundle.backend, "backend_type", "not-real")
    with pytest.raises(BackendUnavailable):
        get_engine(bundle.backend)


class FakeSender:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.published: list[tuple[str, str]] = []

    def publish(self, topic: str, payload: str) -> None:
        if self.fail:
            raise RuntimeError("offline")
        self.published.append((topic, payload))


def test_outbox_worker_only_marks_after_publish(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    event = AlarmEvent(
        event_id="e1",
        event_type=AlarmEventType.OPENED,
        incident_id="i1",
        camera_id="cam",
        roi_id="roi",
        occurred_at_ms=1000,
        state="alarm",
        confidence=0.9,
        model_version="m",
        config_hash="c",
    )
    try:
        store.record_event(event, "topic", "site")
        worker = OutboxWorker(store, FakeSender())
        assert worker.process_once(1000) == 1
        assert store.pending_outbox(1000) == []
    finally:
        store.close()


def test_outbox_worker_survives_offline_broker(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    event = AlarmEvent(
        event_id="e2",
        event_type=AlarmEventType.OPENED,
        incident_id="i2",
        camera_id="cam",
        roi_id="roi",
        occurred_at_ms=1000,
        state="alarm",
        confidence=0.9,
        model_version="m",
        config_hash="c",
    )
    try:
        store.record_event(event, "topic", "site")
        worker = OutboxWorker(store, FakeSender(fail=True))
        assert worker.process_once(1000) == 0
        assert store.pending_outbox(1000) == []
        assert len(store.pending_outbox(3000)) == 1
    finally:
        store.close()


def test_outbox_summary_is_published_instead_of_expired_events(tmp_path: Path) -> None:
    import json

    store = SqliteStore(tmp_path / "shelf.sqlite3")
    sender = FakeSender()
    event = AlarmEvent(
        event_id="old-event",
        event_type=AlarmEventType.OPENED,
        incident_id="old-incident",
        camera_id="cam",
        roi_id="roi",
        occurred_at_ms=1000,
        state="alarm",
        confidence=0.9,
        model_version="m",
        config_hash="c",
    )
    try:
        store.record_event(event, "topic", "site")
        worker = OutboxWorker(
            store,
            sender,
            site_id="site",
            summary_topic="topic/summary",
            ttl_ms=5000,
        )
        assert worker.process_once(20000) == 1
        assert sender.published[0][0] == "topic/summary"
        payload = json.loads(sender.published[0][1])
        assert payload["event_type"] == "offline_summary"
        assert payload["expired_event_count"] == 1
        assert store.pending_outbox(20000) == []
    finally:
        store.close()
