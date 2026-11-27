from __future__ import annotations

from collections.abc import Iterable

from shelf_inspect.config import ConfigBundle
from shelf_inspect.models import Detection, RoiObservation
from shelf_inspect.storage.sqlite_store import SqliteStore

from .roi import RoiEvaluator
from .state_machine import RoiStateMachine


class InspectionPipeline:
    """Wire ROI evaluation, state machines and durable event storage."""

    def __init__(self, bundle: ConfigBundle, store: SqliteStore) -> None:
        self.bundle = bundle
        self.store = store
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

    def process_observations(self, observations: Iterable[RoiObservation]) -> list:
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
                topic = (
                    f"{self.bundle.mqtt.topic_prefix}/"
                    f"{event.camera_id}/{event.roi_id}/events"
                )
                self.store.record_event(event, topic, self.bundle.app.site_id)
                events.append(event)
        return events

    def process_detections(
        self,
        camera_id: str,
        detections: list[Detection],
        timestamp_ms: int,
    ) -> list:
        camera = next((item for item in self.bundle.cameras if item.id == camera_id), None)
        if camera is None:
            raise ValueError(f"unknown camera: {camera_id}")
        observations = self.evaluator.evaluate(camera, detections, timestamp_ms)
        return self.process_observations(observations)
