from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from shelf_inspect.models import AlarmEvent, AlarmEventType, ImageAsset

SCHEMA_VERSION = 1


class SqliteStore:
    """Single-writer SQLite store with a durable MQTT outbox."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            self._connection.execute("PRAGMA busy_timeout=10000")
            self._migrate()

    def _migrate(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    camera_id TEXT NOT NULL,
                    roi_id TEXT NOT NULL,
                    opened_at_ms INTEGER NOT NULL,
                    resolved_at_ms INTEGER,
                    last_observed_at_ms INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_incidents_roi
                    ON incidents(camera_id, roi_id, opened_at_ms);
                CREATE TABLE IF NOT EXISTS alarm_events (
                    event_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at_ms INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    FOREIGN KEY(incident_id) REFERENCES incidents(id)
                );
                CREATE INDEX IF NOT EXISTS idx_alarm_events_time
                    ON alarm_events(occurred_at_ms);
                CREATE TABLE IF NOT EXISTS outbox (
                    event_id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at_ms INTEGER NOT NULL,
                    sent_at_ms INTEGER,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_pending
                    ON outbox(sent_at_ms, next_attempt_at_ms, created_at_ms);
                CREATE TABLE IF NOT EXISTS images (
                    id TEXT PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    synced_at_ms INTEGER
                );
                """
            )
            row = self._connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                self._connection.execute(
                    "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row["value"]) > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema {row['value']} is newer than supported {SCHEMA_VERSION}"
                )

    def record_event(
        self,
        event: AlarmEvent,
        topic: str,
        site_id: str,
        image: ImageAsset | None = None,
    ) -> None:
        payload = event.payload(site_id)
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                if event.event_type is AlarmEventType.OPENED:
                    self._connection.execute(
                        """
                        INSERT INTO incidents(
                            id, camera_id, roi_id, opened_at_ms, resolved_at_ms,
                            last_observed_at_ms, state, model_version, config_hash,
                            payload_json
                        ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.incident_id,
                            event.camera_id,
                            event.roi_id,
                            event.occurred_at_ms,
                            event.occurred_at_ms,
                            event.state,
                            event.model_version,
                            event.config_hash,
                            serialized,
                        ),
                    )
                else:
                    cursor = self._connection.execute(
                        """
                        UPDATE incidents
                        SET resolved_at_ms = ?, last_observed_at_ms = ?, state = ?,
                            payload_json = ?
                        WHERE id = ? AND resolved_at_ms IS NULL
                        """,
                        (
                            event.occurred_at_ms,
                            event.occurred_at_ms,
                            event.state,
                            serialized,
                            event.incident_id,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            f"cannot resolve unknown or already resolved incident: "
                            f"{event.incident_id}"
                        )
                self._connection.execute(
                    """
                    INSERT INTO alarm_events(
                        event_id, incident_id, event_type, occurred_at_ms, payload_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        event.event_id,
                        event.incident_id,
                        event.event_type.value,
                        event.occurred_at_ms,
                        serialized,
                    ),
                )
                self._connection.execute(
                    """
                    INSERT INTO outbox(
                        event_id, topic, payload_json, created_at_ms,
                        attempts, next_attempt_at_ms
                    ) VALUES (?, ?, ?, ?, 0, ?)
                    """,
                    (
                        event.event_id,
                        topic,
                        serialized,
                        event.occurred_at_ms,
                        event.occurred_at_ms,
                    ),
                )
                if image is not None:
                    self._connection.execute(
                        """
                        INSERT OR REPLACE INTO images(
                            id, path, sha256, size_bytes, created_at_ms, synced_at_ms
                        ) VALUES (?, ?, ?, ?, ?, NULL)
                        """,
                        (
                            image.id,
                            image.path,
                            image.sha256,
                            image.size_bytes,
                            image.created_at_ms,
                        ),
                    )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def pending_outbox(self, now_ms: int, limit: int = 50) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self._connection.execute(
                    """
                    SELECT event_id, topic, payload_json, attempts
                    FROM outbox
                    WHERE sent_at_ms IS NULL AND next_attempt_at_ms <= ?
                    ORDER BY created_at_ms ASC
                    LIMIT ?
                    """,
                    (now_ms, limit),
                ).fetchall()
            )

    def mark_sent(self, event_id: str, sent_at_ms: int) -> None:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE outbox SET sent_at_ms = ?, last_error = NULL
                WHERE event_id = ?
                """,
                (sent_at_ms, event_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"unknown outbox event: {event_id}")

    def mark_failed(self, event_id: str, error: str, now_ms: int) -> None:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT attempts FROM outbox WHERE event_id = ?", (event_id,)
            ).fetchone()
            if row is None:
                raise RuntimeError(f"unknown outbox event: {event_id}")
            attempts = int(row["attempts"]) + 1
            delay_ms = min(300_000, 1000 * (2 ** min(attempts, 8)))
            self._connection.execute(
                """
                UPDATE outbox
                SET attempts = ?, next_attempt_at_ms = ?, last_error = ?
                WHERE event_id = ?
                """,
                (attempts, now_ms + delay_ms, error[:1000], event_id),
            )

    def list_incidents(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM incidents
                ORDER BY opened_at_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        incidents: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            incidents.append(item)
        return incidents

    def health(self) -> dict[str, Any]:
        with self._lock:
            incidents = self._connection.execute("SELECT COUNT(*) AS n FROM incidents").fetchone()["n"]
            pending = self._connection.execute(
                "SELECT COUNT(*) AS n FROM outbox WHERE sent_at_ms IS NULL"
            ).fetchone()["n"]
            images = self._connection.execute("SELECT COUNT(*) AS n FROM images").fetchone()["n"]
        return {
            "path": str(self.path),
            "incidents": int(incidents),
            "outbox_pending": int(pending),
            "images": int(images),
            "schema_version": SCHEMA_VERSION,
        }

    def register_image(self, image_id: str, path: str | Path, sha256: str, created_at_ms: int) -> None:
        image_path = Path(path).resolve()
        if not image_path.is_file():
            raise FileNotFoundError(image_path)
        size_bytes = image_path.stat().st_size
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR REPLACE INTO images(
                    id, path, sha256, size_bytes, created_at_ms, synced_at_ms
                ) VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (image_id, str(image_path), sha256, size_bytes, created_at_ms),
            )

    def prune_images(
        self,
        image_root: str | Path,
        now_ms: int,
        max_age_ms: int,
        max_bytes: int,
    ) -> int:
        root = Path(image_root).resolve()
        with self._lock:
            rows = self._connection.execute(
                "SELECT id, path, size_bytes, created_at_ms, synced_at_ms FROM images ORDER BY created_at_ms ASC"
            ).fetchall()
            total = sum(int(row["size_bytes"]) for row in rows)
            delete_ids: list[str] = []
            for row in rows:
                expired = now_ms - int(row["created_at_ms"]) > max_age_ms
                over_quota = total > max_bytes
                if not (expired or over_quota):
                    continue
                path = Path(row["path"]).resolve()
                if root != path and root not in path.parents:
                    raise ValueError(f"image path escapes root: {path}")
                if path.is_file():
                    path.unlink()
                delete_ids.append(str(row["id"]))
                total -= int(row["size_bytes"])
            if delete_ids:
                placeholders = ",".join("?" for _ in delete_ids)
                self._connection.execute(
                    f"DELETE FROM images WHERE id IN ({placeholders})",
                    delete_ids,
                )
                self._connection.commit()
        return len(delete_ids)

    def backup(self, destination: str | Path) -> Path:
        target = Path(destination).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        with self._lock:
            backup_connection = sqlite3.connect(target)
            try:
                self._connection.backup(backup_connection)
            finally:
                backup_connection.close()
        return target

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> SqliteStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def now_ms() -> int:
    return int(time.time() * 1000)
