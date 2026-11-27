from __future__ import annotations

from pathlib import Path

import pytest

from shelf_inspect import models
from shelf_inspect.config import ConfigError, load_config_bundle
from shelf_inspect.detector.roi import RoiEvaluator, point_in_polygon
from shelf_inspect.models import Detection
from shelf_inspect.scheduler.admission import AdmissionController, TaskPriority


def test_point_in_polygon() -> None:
    polygon = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    assert point_in_polygon(0.5, 0.5, polygon)
    assert not point_in_polygon(1.5, 0.5, polygon)


def test_roi_evaluator_product_precedes_empty(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    camera = bundle.cameras[0]
    evaluator = RoiEvaluator()
    detections = [
        Detection("product", 0.8, (0.1, 0.3, 0.2, 0.5)),
        Detection("empty_slot", 0.9, (0.3, 0.3, 0.4, 0.5)),
    ]
    observations = evaluator.evaluate(camera, detections, 1000)
    assert observations[0].status.value == "occupied"
    assert observations[1].status.value == "unknown"


def test_scheduler_rejects_low_priority_under_pressure(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    controller = AdmissionController(bundle.scheduler)
    high = controller.decide(
        "yolo_detect",
        TaskPriority.HIGH,
        models.ResourceSnapshot(npu_util=0.99, memory_util=0.99, disk_util=0.99),
    )
    low = controller.decide(
        "vlm_report",
        TaskPriority.LOW,
        models.ResourceSnapshot(npu_util=0.9, memory_util=0.4, disk_util=0.4),
    )
    assert high.accepted
    assert not low.accepted
    assert low.reason == "npu_load_threshold"


def test_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing config file"):
        load_config_bundle(tmp_path)
