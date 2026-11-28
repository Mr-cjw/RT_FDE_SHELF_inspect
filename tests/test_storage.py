from __future__ import annotations

import uuid
from pathlib import Path

from shelf_inspect.models import AlarmEvent, AlarmEventType
from shelf_inspect.storage.sqlite_store import SqliteStore


def make_event(
    event_type: AlarmEventType,
    incident_id: str,
    event_id: str | None = None,
    timestamp_ms: int = 1000,
) -> AlarmEvent:
    return AlarmEvent(
        event_id=event_id or str(uuid.uuid4()),
        event_type=event_type,
        incident_id=incident_id,
        camera_id="cam",
        roi_id="roi",
        occurred_at_ms=timestamp_ms,
        state="alarm" if event_type is AlarmEventType.OPENED else "normal",
        confidence=0.9,
        model_version="m",
        config_hash="c",
        evidence={},
    )


def test_record_event_and_outbox(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    incident_id = str(uuid.uuid4())
    opened = make_event(AlarmEventType.OPENED, incident_id)
    resolved = make_event(AlarmEventType.RESOLVED, incident_id, timestamp_ms=2000)
    try:
        store.record_event(opened, "topic", "site")
        store.record_event(resolved, "topic", "site")
        assert store.health()["incidents"] == 1
        pending = store.pending_outbox(3000)
        assert len(pending) == 2
        store.mark_sent(opened.event_id, 3000)
        assert len(store.pending_outbox(3000)) == 1
        incidents = store.list_incidents()
        assert incidents[0]["resolved_at_ms"] == 2000
    finally:
        store.close()


def test_outbox_failure_backoff_and_backup(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    incident_id = str(uuid.uuid4())
    event = make_event(AlarmEventType.OPENED, incident_id)
    try:
        store.record_event(event, "topic", "site")
        store.mark_failed(event.event_id, "offline", 1000)
        assert len(store.pending_outbox(1000)) == 0
        assert len(store.pending_outbox(3000)) == 1
        backup = store.backup(tmp_path / "backup.sqlite3")
        assert backup.is_file()
        assert backup.stat().st_size > 0
    finally:
        store.close()


def test_image_pruning(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    first = root / "first.jpg"
    second = root / "second.jpg"
    first.write_bytes(b"x" * 10)
    second.write_bytes(b"y" * 10)
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    try:
        store.register_image("1", first, "a" * 64, 1000)
        store.register_image("2", second, "b" * 64, 2000)
        removed = store.prune_images(root, now_ms=10000, max_age_ms=500, max_bytes=100)
        assert removed == 2
        assert not first.exists()
        assert not second.exists()
        assert store.health()["images"] == 0
    finally:
        store.close()


def test_image_quota_is_a_hard_limit(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    paths = []
    for index in range(3):
        path = root / f"{index}.jpg"
        path.write_bytes(b"x" * 10)
        paths.append(path)
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    try:
        for index, path in enumerate(paths):
            store.register_image(str(index), path, f"{index:064x}", 1000 + index)
        removed = store.prune_images(root, now_ms=2000, max_age_ms=100000, max_bytes=15)
        assert removed == 2
        assert store.health()["images"] == 1
    finally:
        store.close()


def test_old_outbox_events_are_coalesced_into_summary(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    incident_id = str(uuid.uuid4())
    opened = make_event(AlarmEventType.OPENED, incident_id, timestamp_ms=1000)
    resolved = make_event(AlarmEventType.RESOLVED, incident_id, timestamp_ms=2000)
    try:
        store.record_event(opened, "topic", "site")
        store.record_event(resolved, "topic", "site")
        summary_id = store.coalesce_outbox(
            now_ms=20000,
            ttl_ms=5000,
            site_id="site",
            summary_topic="topic/summary",
        )
        assert summary_id is not None
        pending = store.pending_outbox(20000)
        assert [row["event_id"] for row in pending] == [summary_id]
        import json

        payload = json.loads(pending[0]["payload_json"])
        assert payload["event_type"] == "offline_summary"
        assert payload["expired_event_count"] == 2
        assert payload["items"][0]["event_type"] == "incident_resolved"
        assert store.health()["outbox_pending"] == 1
        # A summary is not recursively coalesced into another summary.
        assert (
            store.coalesce_outbox(
                now_ms=100000,
                ttl_ms=1,
                site_id="site",
                summary_topic="topic/summary",
            )
            is None
        )
    finally:
        store.close()


def test_schema_v1_outbox_is_migrated(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1');
        CREATE TABLE outbox (
            event_id TEXT PRIMARY KEY,
            topic TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at_ms INTEGER NOT NULL,
            sent_at_ms INTEGER,
            last_error TEXT
        );
        """
    )
    connection.close()
    store = SqliteStore(path)
    try:
        columns = {
            row["name"]
            for row in store._connection.execute("PRAGMA table_info(outbox)").fetchall()
        }
        assert "expired_at_ms" in columns
        assert "expire_reason" in columns
        version = store._connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        assert version == "2"
    finally:
        store.close()


def test_sent_outbox_retention_is_pruned(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    event = make_event(AlarmEventType.OPENED, str(uuid.uuid4()))
    try:
        store.record_event(event, "topic", "site")
        store.mark_sent(event.event_id, 1000)
        assert store.prune_outbox(now_ms=20000, retention_ms=5000) == 1
        assert store.health()["outbox_pending"] == 0
    finally:
        store.close()
