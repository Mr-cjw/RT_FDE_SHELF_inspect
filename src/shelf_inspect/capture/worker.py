from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from shelf_inspect.config import CameraConfig
from shelf_inspect.scheduler.frames import LatestFrameQueue

from .sources import CameraSource

logger = logging.getLogger(__name__)


class CameraWorker(threading.Thread):
    """Capture one camera without blocking the inference loop."""

    def __init__(
        self,
        camera: CameraConfig,
        source: CameraSource,
        queue: LatestFrameQueue,
        stop_event: threading.Event,
        on_health: Callable[[str, dict], None] | None = None,
    ) -> None:
        super().__init__(name=f"camera-{camera.id}", daemon=True)
        self.camera = camera
        self.source = source
        self.queue = queue
        self.stop_event = stop_event
        self.on_health = on_health

    def _publish_health(self) -> None:
        if self.on_health is None:
            return
        try:
            health = self.source.health()
        except Exception as exc:
            health = {"connected": False, "last_error": str(exc)}
        health.update(self.queue.health_fields())
        try:
            self.on_health(self.camera.id, health)
        except Exception:
            logger.exception("camera health callback failed: %s", self.camera.id)

    def run(self) -> None:
        interval = 1.0 / self.camera.fps
        next_frame_at = time.monotonic()
        try:
            while not self.stop_event.is_set():
                try:
                    frame = self.source.read()
                except Exception as exc:
                    logger.exception("camera read failed: %s", self.camera.id)
                    frame = None
                    if hasattr(self.source, "last_error"):
                        self.source.last_error = str(exc)  # type: ignore[attr-defined]
                if frame is not None:
                    self.queue.put(frame)
                self._publish_health()

                now = time.monotonic()
                if now < next_frame_at:
                    self.stop_event.wait(next_frame_at - now)
                next_frame_at += interval
                if next_frame_at < now:
                    next_frame_at = now + interval
        finally:
            self.source.close()
            self._publish_health()
