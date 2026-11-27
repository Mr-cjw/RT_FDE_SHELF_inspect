from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from shelf_inspect.models import ResourceSnapshot
from shelf_inspect.scheduler.admission import AdmissionController, TaskPriority


class VlmTaskKind(str, Enum):
    REPORT = "vlm_report"
    HARD_SAMPLE_REVIEW = "hard_sample_filter"
    SKU_REGISTRATION = "sku_registration"


@dataclass(frozen=True)
class VlmTask:
    task_id: str
    kind: VlmTaskKind
    image_uri: str
    structured_context: Mapping[str, Any] = field(default_factory=dict)
    prompt: str = ""


@dataclass(frozen=True)
class VlmReviewResult:
    task_id: str
    summary: str
    confidence: float
    needs_human_review: bool
    raw: Mapping[str, Any]


class VlmBackend(Protocol):
    def run(self, task: VlmTask) -> str: ...


class DisabledVlmBackend:
    def run(self, task: VlmTask) -> str:
        raise RuntimeError("VLM backend is disabled; enable it only after target-hardware validation")


class VlmReviewAgent:
    """Low-priority VLM gate with strict JSON output validation.

    This class does not embed a model. It gives an integration partner a
    validated boundary for Qwen-VL or another local VLM backend.
    """

    def __init__(self, backend: VlmBackend, admission: AdmissionController) -> None:
        self.backend = backend
        self.admission = admission

    def review(self, task: VlmTask, snapshot: ResourceSnapshot) -> VlmReviewResult | None:
        task_name = self.admission.config.low_priority_tasks[0] if self.admission.config.low_priority_tasks else task.kind.value
        decision = self.admission.decide(task_name, TaskPriority.LOW, snapshot)
        if not decision.accepted:
            return None
        raw_text = self.backend.run(task)
        try:
            raw = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError("VLM output is not valid JSON") from exc
        if not isinstance(raw, dict):
            raise ValueError("VLM output must be a JSON object")
        summary = raw.get("summary")
        confidence = raw.get("confidence")
        needs_human_review = raw.get("needs_human_review")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("VLM output.summary is required")
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not 0.0 <= float(confidence) <= 1.0
        ):
            raise ValueError("VLM output.confidence must be between 0 and 1")
        if not isinstance(needs_human_review, bool):
            raise ValueError("VLM output.needs_human_review must be boolean")
        return VlmReviewResult(
            task_id=task.task_id,
            summary=summary.strip(),
            confidence=float(confidence),
            needs_human_review=needs_human_review,
            raw=raw,
        )
