from __future__ import annotations

import shutil
from pathlib import Path

from shelf_inspect.models import ResourceSnapshot


def _memory_util() -> float:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return 0.0
    values: dict[str, int] = {}
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                values[parts[0].rstrip(":")] = int(parts[1])
            except ValueError:
                continue
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, 1.0 - available / total))


def probe_resources(path: str | Path = ".", queue_size: int = 0) -> ResourceSnapshot:
    target = Path(path)
    try:
        usage = shutil.disk_usage(target)
        disk_util = usage.used / usage.total if usage.total else 0.0
    except OSError:
        disk_util = 0.0
    return ResourceSnapshot(
        npu_util=None,
        memory_util=_memory_util(),
        disk_util=max(0.0, min(1.0, disk_util)),
        queue_size=queue_size,
    )
