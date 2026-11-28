from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RoiStatus(str, Enum):
    OCCUPIED = "occupied"
    EMPTY = "empty"
    UNKNOWN = "unknown"


class AlarmEventType(str, Enum):
    OPENED = "incident_opened"
    RESOLVED = "incident_resolved"


@dataclass(frozen=True)
class Detection:
    """Backend-neutral detection with normalized xyxy coordinates."""

    class_name: str
    confidence: float
    bbox: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        x1, y1, x2, y2 = self.bbox
        if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
            raise ValueError("bbox must be normalized xyxy with x1<x2 and y1<y2")


@dataclass(frozen=True)
class Frame:
    camera_id: str
    index: int
    timestamp_ms: int
    image: Any = None
    meta: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ImageAsset:
    id: str
    path: str
    sha256: str
    size_bytes: int
    created_at_ms: int


@dataclass(frozen=True)
class RoiObservation:
    camera_id: str
    roi_id: str
    timestamp_ms: int
    status: RoiStatus
    confidence: float
    evidence: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AlarmEvent:
    event_id: str
    event_type: AlarmEventType
    incident_id: str
    camera_id: str
    roi_id: str
    occurred_at_ms: int
    state: str
    confidence: float
    model_version: str
    config_hash: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def payload(self, site_id: str) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "site_id": site_id,
            "event_id": self.event_id,
            "event_type": self.event_type.value,
            "incident_id": self.incident_id,
            "camera_id": self.camera_id,
            "roi_id": self.roi_id,
            "occurred_at_ms": self.occurred_at_ms,
            "state": self.state,
            "confidence": round(self.confidence, 6),
            "model_version": self.model_version,
            "config_hash": self.config_hash,
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True)
class ResourceSnapshot:
    npu_util: float | None
    memory_util: float
    disk_util: float
    queue_size: int = 0

    def __post_init__(self) -> None:
        for name in ("memory_util", "disk_util"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1")
        if self.npu_util is not None and not 0.0 <= self.npu_util <= 1.0:
            raise ValueError("npu_util must be between 0 and 1 when provided")
