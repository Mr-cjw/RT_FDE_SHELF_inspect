from __future__ import annotations

from shelf_inspect.status import ServiceStatus


def test_ready_requires_backend_frame_and_connected_camera() -> None:
    status = ServiceStatus(heartbeat_timeout_ms=5000)
    status.mark_ready()
    status.mark_frame()
    status.update_camera("cam", {"connected": False})
    assert status.snapshot()["ready"] is False
    assert status.snapshot()["degraded"] is True
    status.update_camera("cam", {"connected": True})
    assert status.snapshot()["ready"] is True
    assert status.snapshot()["degraded"] is False
