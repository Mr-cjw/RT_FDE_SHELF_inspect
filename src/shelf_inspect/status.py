from __future__ import annotations

import threading
import time
from typing import Any


class ServiceStatus:
    def __init__(self, heartbeat_timeout_ms: int) -> None:
        self.heartbeat_timeout_ms = heartbeat_timeout_ms
        self._lock = threading.Lock()
        self.backend_ready = False
        self.backend_error: str | None = None
        self.last_frame_at_ms: int | None = None
        self.frames = 0
        self.events = 0
        self.started_at_ms = int(time.time() * 1000)

    def mark_ready(self) -> None:
        with self._lock:
            self.backend_ready = True
            self.backend_error = None

    def mark_backend_error(self, error: str) -> None:
        with self._lock:
            self.backend_ready = False
            self.backend_error = error

    def mark_frame(self) -> None:
        with self._lock:
            self.frames += 1
            self.last_frame_at_ms = int(time.time() * 1000)

    def mark_events(self, count: int) -> None:
        with self._lock:
            self.events += count

    def snapshot(self) -> dict[str, Any]:
        now = int(time.time() * 1000)
        with self._lock:
            heartbeat_ok = (
                self.last_frame_at_ms is not None
                and now - self.last_frame_at_ms <= self.heartbeat_timeout_ms
            )
            return {
                "ready": bool(self.backend_ready and heartbeat_ok),
                "backend_ready": self.backend_ready,
                "backend_error": self.backend_error,
                "last_frame_at_ms": self.last_frame_at_ms,
                "frames": self.frames,
                "events": self.events,
                "uptime_ms": now - self.started_at_ms,
            }
