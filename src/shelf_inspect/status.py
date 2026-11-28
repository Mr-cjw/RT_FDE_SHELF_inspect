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
        self.cameras: dict[str, dict[str, Any]] = {}
        self.resources: dict[str, Any] = {}
        self.config_reload: dict[str, Any] = {
            "enabled": True,
            "last_attempt_at_ms": None,
            "last_success_at_ms": None,
            "last_error": None,
            "active_hash": None,
        }
        self.started_at_ms = int(time.time() * 1000)

    def mark_ready(self) -> None:
        with self._lock:
            self.backend_ready = True
            self.backend_error = None

    def mark_backend_error(self, error: str) -> None:
        with self._lock:
            self.backend_ready = False
            self.backend_error = error

    def mark_frame(self, camera_id: str | None = None) -> None:
        with self._lock:
            self.frames += 1
            self.last_frame_at_ms = int(time.time() * 1000)
            if camera_id is not None:
                camera = dict(self.cameras.get(camera_id, {}))
                camera["frames_inferred"] = int(camera.get("frames_inferred", 0)) + 1
                self.cameras[camera_id] = camera

    def mark_events(self, count: int) -> None:
        with self._lock:
            self.events += count

    def update_camera(self, camera_id: str, health: dict[str, Any]) -> None:
        with self._lock:
            camera = dict(self.cameras.get(camera_id, {}))
            camera.update(health)
            self.cameras[camera_id] = camera

    def update_resources(self, resources: dict[str, Any]) -> None:
        with self._lock:
            self.resources = dict(resources)

    def mark_config_reload(self, active_hash: str, error: str | None = None) -> None:
        with self._lock:
            now = int(time.time() * 1000)
            self.config_reload["last_attempt_at_ms"] = now
            self.config_reload["active_hash"] = active_hash
            if error is None:
                self.config_reload["last_success_at_ms"] = now
                self.config_reload["last_error"] = None
            else:
                self.config_reload["last_error"] = error

    def snapshot(self) -> dict[str, Any]:
        now = int(time.time() * 1000)
        with self._lock:
            heartbeat_ok = (
                self.last_frame_at_ms is not None
                and now - self.last_frame_at_ms <= self.heartbeat_timeout_ms
            )
            cameras = {camera_id: dict(value) for camera_id, value in self.cameras.items()}
            cameras_ok = bool(cameras) and any(
                bool(value.get("connected")) for value in cameras.values()
            )
            degraded = bool(cameras) and not all(
                bool(value.get("connected")) for value in cameras.values()
            )
            return {
                "ready": bool(self.backend_ready and heartbeat_ok and cameras_ok),
                "degraded": degraded,
                "backend_ready": self.backend_ready,
                "backend_error": self.backend_error,
                "last_frame_at_ms": self.last_frame_at_ms,
                "frames": self.frames,
                "events": self.events,
                "cameras": cameras,
                "resources": dict(self.resources),
                "config_reload": dict(self.config_reload),
                "uptime_ms": now - self.started_at_ms,
            }
