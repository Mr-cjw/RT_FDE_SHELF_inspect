from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from shelf_inspect.config import SchedulerConfig
from shelf_inspect.models import ResourceSnapshot


class TaskPriority(IntEnum):
    HIGH = 0
    LOW = 1


@dataclass(frozen=True)
class AdmissionDecision:
    accepted: bool
    reason: str
    priority: TaskPriority


class AdmissionController:
    """Cooperative admission control.

    It does not claim hardware pre-emption. High-priority work is admitted so
    the caller can protect the detection loop; low-priority work is rejected
    when the configured resource envelope has no headroom.
    """

    def __init__(self, config: SchedulerConfig) -> None:
        self.config = config

    def decide(
        self,
        task_name: str,
        priority: TaskPriority,
        snapshot: ResourceSnapshot,
    ) -> AdmissionDecision:
        if priority is TaskPriority.HIGH:
            return AdmissionDecision(True, "high_priority_reserved", priority)

        queue_limit = self.config.low_priority_queue_size
        if snapshot.queue_size >= queue_limit:
            return AdmissionDecision(False, "low_priority_queue_full", priority)
        if snapshot.npu_util is not None and snapshot.npu_util >= self.config.npu_load_threshold:
            return AdmissionDecision(False, "npu_load_threshold", priority)
        if snapshot.memory_util >= self.config.memory_threshold:
            return AdmissionDecision(False, "memory_threshold", priority)
        if snapshot.disk_util >= self.config.disk_threshold:
            return AdmissionDecision(False, "disk_threshold", priority)
        return AdmissionDecision(True, f"accepted:{task_name}", priority)
