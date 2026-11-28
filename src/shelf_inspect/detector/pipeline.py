from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from shelf_inspect.config import ConfigBundle
from shelf_inspect.models import AlarmEventType, Detection, Frame, RoiObservation
from shelf_inspect.storage.screenshots import ScreenshotManager
from shelf_inspect.storage.sqlite_store import SqliteStore

from .roi import RoiEvaluator
from .state_machine import RoiStateMachine

logger = logging.getLogger(__name__)


class InspectionPipeline:
    """Wire ROI evaluation, state machines and durable event storage."""

    def __init__(
        self,
        bundle: ConfigBundle,
        store: SqliteStore,
        screenshot_manager: ScreenshotManager | None = None,
    ) -> None:
        self.bundle = bundle
        self.store = store
        self.screenshot_manager = screenshot_manager
        if self.screenshot_manager is None and bundle.app.screenshot.enabled:
            self.screenshot_manager = ScreenshotManager(
                bundle.app.data_dir,
                jpeg_quality=bundle.app.screenshot.jpeg_quality,
            )
        self.evaluator = RoiEvaluator(
            confidence_threshold=bundle.backend.postprocess.confidence_threshold
        )
        self.machines: dict[tuple[str, str], RoiStateMachine] = {}
        for camera in bundle.cameras:
            for roi in camera.rois:
                self.machines[(camera.id, roi.id)] = RoiStateMachine(
                    camera.id,
                    roi.id,
                    bundle.alarm.for_roi(camera.id, roi.id),
                )

    def reconfigure(self, bundle: ConfigBundle) -> None:
        self.bundle = bundle
        self.evaluator.confidence_threshold = bundle.backend.postprocess.confidence_threshold
        for camera in bundle.cameras:
            for roi in camera.rois:
                machine = self.machines.get((camera.id, roi.id))
                if machine is not None:
                    machine.policy = bundle.alarm.for_roi(camera.id, roi.id)
        if self.screenshot_manager is not None:
            self.screenshot_manager.jpeg_quality = bundle.app.screenshot.jpeg_quality

    def process_observations(
        self,
        observations: Iterable[RoiObservation],
        frame_image: Any = None,
    ) -> list:
        events = []
        for observation in observations:
            machine = self.machines.get((observation.camera_id, observation.roi_id))
            if machine is None:
                raise ValueError(
                    f"unknown ROI: {observation.camera_id}/{observation.roi_id}"
                )
            event = machine.update(
                observation,
                self.bundle.backend.model_version,
                self.bundle.config_hash,
            )
            if event is not None:
                image_asset = None
                if (
                    event.event_type is AlarmEventType.OPENED
                    and frame_image is not None
                    and self.screenshot_manager is not None
                ):
                    try:
                        image_asset = self.screenshot_manager.capture(
                            image_id=event.event_id,
                            image=frame_image,
                            camera_id=event.camera_id,
                            roi_id=event.roi_id,
                            timestamp_ms=event.occurred_at_ms,
                        )
                        event = replace(
                            event,
                            evidence={
                                **event.evidence,
                                "screenshot": {
                                    "id": image_asset.id,
                                    "path": image_asset.path,
                                    "sha256": image_asset.sha256,
                                    "size_bytes": image_asset.size_bytes,
                                },
                            },
                        )
                    except Exception as exc:
                        event = replace(
                            event,
                            evidence={
                                **event.evidence,
                                "screenshot_error": str(exc)[:300],
                            },
                        )
                topic = (
                    f"{self.bundle.mqtt.topic_prefix}/"
                    f"{event.camera_id}/{event.roi_id}/events"
                )
                try:
                    self.store.record_event(
                        event,
                        topic,
                        self.bundle.app.site_id,
                        image=image_asset,
                    )
                except Exception:
                    if image_asset is not None:
                        Path(image_asset.path).unlink(missing_ok=True)
                    raise
                if image_asset is not None:
                    try:
                        self.store.prune_images(
                            image_root=self.bundle.app.data_dir / "screenshots",
                            now_ms=event.occurred_at_ms,
                            max_age_ms=self.bundle.app.screenshot.max_age_ms,
                            max_bytes=self.bundle.app.screenshot.max_bytes,
                        )
                    except Exception:
                        # Cleanup failure must not lose an already persisted alarm.
                        logger.exception("failed to prune screenshot storage")
                events.append(event)
        return events

    def process_detections(
        self,
        camera_id: str,
        detections: list[Detection],
        timestamp_ms: int,
        frame_image: Any = None,
    ) -> list:
        camera = next((item for item in self.bundle.cameras if item.id == camera_id), None)
        if camera is None:
            raise ValueError(f"unknown camera: {camera_id}")
        observations = self.evaluator.evaluate(camera, detections, timestamp_ms)
        return self.process_observations(observations, frame_image=frame_image)

    def process_frame(self, frame: Frame, detections: list[Detection]) -> list:
        return self.process_detections(
            frame.camera_id,
            detections,
            frame.timestamp_ms,
            frame_image=frame.image,
        )
