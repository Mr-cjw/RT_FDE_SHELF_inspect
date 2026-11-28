from __future__ import annotations

import threading
from pathlib import Path

from shelf_inspect.capture.worker import CameraWorker
from shelf_inspect.config import load_config_bundle
from shelf_inspect.models import Frame
from shelf_inspect.scheduler.frames import LatestFrameQueue, RoundRobinFrameSelector


def frame(camera_id: str, index: int) -> Frame:
    return Frame(camera_id=camera_id, index=index, timestamp_ms=index)


def test_latest_frame_queue_drops_oldest() -> None:
    queue = LatestFrameQueue(maxsize=2)
    assert queue.put(frame("cam", 0)) is False
    assert queue.put(frame("cam", 1)) is False
    assert queue.put(frame("cam", 2)) is True
    metrics = queue.metrics()
    assert metrics.enqueued == 3
    assert metrics.dropped == 1
    assert metrics.depth == 2
    assert queue.get_nowait().index == 1
    assert queue.get_nowait().index == 2
    assert queue.get_nowait() is None


def test_round_robin_selector_avoids_single_camera_starvation() -> None:
    first = LatestFrameQueue(maxsize=4)
    second = LatestFrameQueue(maxsize=4)
    first.put(frame("a", 1))
    second.put(frame("b", 2))
    first.put(frame("a", 3))
    second.put(frame("b", 4))
    selector = RoundRobinFrameSelector([("a", first), ("b", second)])
    selected = [selector.next_frame().index for _ in range(4)]  # type: ignore[union-attr]
    assert selected == [1, 2, 3, 4]


class FakeSource:
    camera_id = "cam"

    def __init__(self) -> None:
        self.closed = False
        self.frames = 0

    def read(self) -> Frame:
        self.frames += 1
        return frame(self.camera_id, self.frames)

    def health(self) -> dict:
        return {"connected": not self.closed, "frames": self.frames}

    def close(self) -> None:
        self.closed = True


def test_camera_worker_reports_queue_backlog(config_dir: Path) -> None:
    camera = load_config_bundle(config_dir).cameras[0]
    source = FakeSource()
    queue = LatestFrameQueue(maxsize=1)
    stop = threading.Event()
    observed = threading.Event()
    last_health: dict = {}

    def on_health(_camera_id: str, health: dict) -> None:
        last_health.update(health)
        if health.get("frames_enqueued", 0) >= 3:
            observed.set()

    worker = CameraWorker(camera, source, queue, stop, on_health=on_health)
    worker.start()
    try:
        assert observed.wait(timeout=2)
        assert last_health["frames_dropped"] >= 1
        assert last_health["queue_depth"] == 1
    finally:
        stop.set()
        worker.join(timeout=2)
    assert not worker.is_alive()
    assert source.closed


def test_resource_probe_returns_bounded_snapshot(tmp_path: Path) -> None:
    from shelf_inspect.common.resources import probe_resources

    snapshot = probe_resources(tmp_path, queue_size=3)
    assert 0.0 <= snapshot.memory_util <= 1.0
    assert 0.0 <= snapshot.disk_util <= 1.0
    assert snapshot.queue_size == 3
