from __future__ import annotations

from shelf_inspect.config import ConfigBundle


def hot_reload_error(current: ConfigBundle, candidate: ConfigBundle) -> str | None:
    """Return why a new bundle requires restart, or None if it is hot-reloadable."""
    if candidate.backend != current.backend:
        return "backend/model changes require restart"
    if candidate.cameras != current.cameras:
        return "camera/ROI changes require restart"
    if candidate.mqtt != current.mqtt:
        return "MQTT changes require restart"
    if candidate.app.site_id != current.app.site_id:
        return "site_id changes require restart"
    if candidate.app.data_dir != current.app.data_dir:
        return "data_dir changes require restart"
    if candidate.app.api != current.app.api:
        return "API changes require restart"
    if candidate.app.runtime != current.app.runtime:
        return "runtime timing changes require restart"
    if candidate.scheduler.camera_queue_size != current.scheduler.camera_queue_size:
        return "camera_queue_size changes require restart"
    if candidate.app.screenshot.enabled != current.app.screenshot.enabled:
        return "screenshot enable/disable requires restart"
    return None
