from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import Any

from shelf_inspect.models import Frame


@dataclass(frozen=True)
class FrameQueueMetrics:
    enqueued: int
    dropped: int
    depth: int
    max_depth: int

    def as_dict(self) -> dict[str, int]:
        return {
            "frames_enqueued": self.enqueued,
            "frames_dropped": self.dropped,
            "queue_depth": self.depth,
            "queue_max_depth": self.max_depth,
        }


class LatestFrameQueue:
    """Bounded queue that keeps the freshest frames under load."""

    def __init__(self, maxsize: int = 2) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self.maxsize = maxsize
        self._queue: deque[Frame] = deque()
        self._lock = threading.Lock()
        self._enqueued = 0
        self._dropped = 0

    def put(self, frame: Frame) -> bool:
        with self._lock:
            dropped = False
            if len(self._queue) >= self.maxsize:
                self._queue.popleft()
                self._dropped += 1
                dropped = True
            self._queue.append(frame)
            self._enqueued += 1
            return dropped

    def get_nowait(self) -> Frame | None:
        with self._lock:
            if not self._queue:
                return None
            return self._queue.popleft()

    def metrics(self) -> FrameQueueMetrics:
        with self._lock:
            return FrameQueueMetrics(
                enqueued=self._enqueued,
                dropped=self._dropped,
                depth=len(self._queue),
                max_depth=self.maxsize,
            )

    def health_fields(self) -> dict[str, Any]:
        return self.metrics().as_dict()


class RoundRobinFrameSelector:
    """Select at most one queued frame per camera in round-robin order."""

    def __init__(self, queues: list[tuple[str, LatestFrameQueue]]) -> None:
        self.queues = queues
        self._cursor = 0

    def next_frame(self) -> Frame | None:
        if not self.queues:
            return None
        for offset in range(len(self.queues)):
            index = (self._cursor + offset) % len(self.queues)
            frame = self.queues[index][1].get_nowait()
            if frame is not None:
                self._cursor = (index + 1) % len(self.queues)
                return frame
        return None
