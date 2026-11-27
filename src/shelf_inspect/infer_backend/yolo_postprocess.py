from __future__ import annotations

from typing import Any

from shelf_inspect.config import BackendConfig
from shelf_inspect.models import Detection


def _nms(boxes: Any, scores: Any, iou_threshold: float) -> list[int]:
    import numpy as np

    if len(boxes) == 0:
        return []
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        index = int(order[0])
        keep.append(index)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[index], x1[order[1:]])
        yy1 = np.maximum(y1[index], y1[order[1:]])
        xx2 = np.minimum(x2[index], x2[order[1:]])
        yy2 = np.minimum(y2[index], y2[order[1:]])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        union = areas[index] + areas[order[1:]] - inter
        iou = inter / np.maximum(union, 1e-9)
        order = order[1:][iou <= iou_threshold]
    return keep


def postprocess_yolo_output(
    output: Any,
    config: BackendConfig,
    original_width: int,
    original_height: int,
    ratio: float,
    pad_x: float,
    pad_y: float,
) -> list[Detection]:
    """Convert a common YOLOv8 tensor layout to normalized detections.

    Supported layouts:
      (1, 4+C, N), (1, N, 4+C), (1, 5+C, N), (1, N, 5+C)

    For the 5+C form the fifth channel is treated as objectness. This is a
    generic adapter; model-specific exports still require contract tests.
    """
    import numpy as np

    predictions = np.asarray(output)
    if predictions.ndim == 3:
        predictions = predictions[0]
    if predictions.ndim != 2:
        raise ValueError(f"unsupported YOLO output shape: {predictions.shape}")
    class_count = len(config.class_names)
    if predictions.shape[0] in {4 + class_count, 5 + class_count}:
        predictions = predictions.T
    if predictions.shape[1] not in {4 + class_count, 5 + class_count}:
        raise ValueError(
            f"YOLO output columns {predictions.shape[1]} do not match "
            f"{class_count} configured classes"
        )
    has_objectness = predictions.shape[1] == 5 + class_count
    table = predictions.astype("float32", copy=False)
    boxes_xywh = table[:, :4]
    if has_objectness:
        objectness = table[:, 4]
        class_scores = table[:, 5:]
    else:
        objectness = np.ones_like(table[:, 4])
        class_scores = table[:, 4:]
    class_ids = class_scores.argmax(axis=1)
    scores = objectness * class_scores[np.arange(class_scores.shape[0]), class_ids]
    mask = scores >= config.postprocess.confidence_threshold
    boxes_xywh = boxes_xywh[mask]
    scores = scores[mask]
    class_ids = class_ids[mask]
    if boxes_xywh.size == 0:
        return []

    xy = boxes_xywh[:, :2]
    wh = boxes_xywh[:, 2:4]
    xyxy = np.concatenate([xy - wh / 2, xy + wh / 2], axis=1)
    pixel_boxes = np.empty_like(xyxy)
    pixel_boxes[:, 0] = (xyxy[:, 0] - pad_x) / ratio
    pixel_boxes[:, 1] = (xyxy[:, 1] - pad_y) / ratio
    pixel_boxes[:, 2] = (xyxy[:, 2] - pad_x) / ratio
    pixel_boxes[:, 3] = (xyxy[:, 3] - pad_y) / ratio
    pixel_boxes[:, 0::2] = np.clip(pixel_boxes[:, 0::2] / original_width, 0, 1)
    pixel_boxes[:, 1::2] = np.clip(pixel_boxes[:, 1::2] / original_height, 0, 1)
    valid = (pixel_boxes[:, 2] > pixel_boxes[:, 0]) & (
        pixel_boxes[:, 3] > pixel_boxes[:, 1]
    )
    pixel_boxes = pixel_boxes[valid]
    scores = scores[valid]
    class_ids = class_ids[valid]

    keep: list[int] = []
    for class_id in np.unique(class_ids):
        class_indices = np.where(class_ids == class_id)[0]
        class_keep = _nms(
            pixel_boxes[class_indices],
            scores[class_indices],
            config.postprocess.iou_threshold,
        )
        keep.extend(int(class_indices[index]) for index in class_keep)
    keep = sorted(keep, key=lambda index: float(scores[index]), reverse=True)
    keep = keep[: config.postprocess.max_detections]
    return [
        Detection(
            class_name=config.class_names[int(class_ids[index])],
            confidence=float(scores[index]),
            bbox=tuple(float(value) for value in pixel_boxes[index]),
        )
        for index in keep
    ]
