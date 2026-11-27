from __future__ import annotations

import uuid
from enum import Enum

from shelf_inspect.config import AlarmPolicy
from shelf_inspect.models import AlarmEvent, AlarmEventType, RoiObservation, RoiStatus


class RoiPhase(str, Enum):
    NORMAL = "normal"
    SUSPECT = "suspect"
    ALARM = "alarm"
    RECOVERING = "recovering"


class RoiStateMachine:
    """Timestamp-based shelf state machine for one camera/ROI pair.

    The state machine only reacts to explicit backend observations. Missing
    inference or camera health must be handled by the caller and must not be
    converted into an empty-shelf observation.
    """

    def __init__(self, camera_id: str, roi_id: str, policy: AlarmPolicy) -> None:
        self.camera_id = camera_id
        self.roi_id = roi_id
        self.policy = policy
        self.phase = RoiPhase.NORMAL
        self.empty_since_ms: int | None = None
        self.occupied_since_ms: int | None = None
        self.unknown_since_ms: int | None = None
        self.incident_id: str | None = None
        self.last_timestamp_ms: int | None = None
        self.last_alarm_closed_ms: int | None = None

    def _event(
        self,
        observation: RoiObservation,
        event_type: AlarmEventType,
        incident_id: str,
        state: str,
        model_version: str,
        config_hash: str,
    ) -> AlarmEvent:
        evidence = dict(observation.evidence)
        evidence.update(
            {
                "roi_phase": self.phase.value,
                "observation_status": observation.status.value,
            }
        )
        return AlarmEvent(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            incident_id=incident_id,
            camera_id=self.camera_id,
            roi_id=self.roi_id,
            occurred_at_ms=observation.timestamp_ms,
            state=state,
            confidence=observation.confidence,
            model_version=model_version,
            config_hash=config_hash,
            evidence=evidence,
        )

    def _open_alarm(
        self,
        observation: RoiObservation,
        model_version: str,
        config_hash: str,
    ) -> AlarmEvent:
        self.incident_id = str(uuid.uuid4())
        self.phase = RoiPhase.ALARM
        self.occupied_since_ms = None
        return self._event(
            observation,
            AlarmEventType.OPENED,
            self.incident_id,
            RoiPhase.ALARM.value,
            model_version,
            config_hash,
        )

    def _close_alarm(
        self,
        observation: RoiObservation,
        model_version: str,
        config_hash: str,
    ) -> AlarmEvent:
        incident_id = self.incident_id
        if incident_id is None:
            raise RuntimeError("cannot close an alarm without an incident id")
        self.phase = RoiPhase.NORMAL
        self.incident_id = None
        self.empty_since_ms = None
        self.occupied_since_ms = None
        self.unknown_since_ms = None
        self.last_alarm_closed_ms = observation.timestamp_ms
        return self._event(
            observation,
            AlarmEventType.RESOLVED,
            incident_id,
            RoiPhase.NORMAL.value,
            model_version,
            config_hash,
        )

    def update(
        self,
        observation: RoiObservation,
        model_version: str,
        config_hash: str,
    ) -> AlarmEvent | None:
        if observation.camera_id != self.camera_id or observation.roi_id != self.roi_id:
            raise ValueError("observation does not belong to this state machine")
        if self.last_timestamp_ms is not None and observation.timestamp_ms < self.last_timestamp_ms:
            raise ValueError("observation timestamps must be monotonic")
        self.last_timestamp_ms = observation.timestamp_ms

        if observation.confidence < self.policy.min_confidence:
            status = RoiStatus.UNKNOWN
        else:
            status = observation.status

        if status is RoiStatus.UNKNOWN:
            if self.unknown_since_ms is None:
                self.unknown_since_ms = observation.timestamp_ms
            if self.phase is RoiPhase.SUSPECT:
                elapsed = observation.timestamp_ms - (self.empty_since_ms or observation.timestamp_ms)
                if observation.timestamp_ms - self.unknown_since_ms >= self.policy.unknown_reset_ms:
                    self.phase = RoiPhase.NORMAL
                    self.empty_since_ms = None
                elif elapsed < 0:
                    self.empty_since_ms = None
            elif self.phase is RoiPhase.RECOVERING:
                # Product evidence disappeared before recovery completed; keep
                # the active incident open rather than claiming recovery.
                self.phase = RoiPhase.ALARM
                self.occupied_since_ms = None
            return None

        had_unknown = self.unknown_since_ms is not None
        self.unknown_since_ms = None

        if status is RoiStatus.EMPTY:
            self.occupied_since_ms = None
            if had_unknown and self.phase in {RoiPhase.NORMAL, RoiPhase.SUSPECT}:
                # Do not count an evidence gap as empty dwell time.
                self.empty_since_ms = observation.timestamp_ms
                self.phase = RoiPhase.SUSPECT
            if self.phase is RoiPhase.RECOVERING:
                self.phase = RoiPhase.ALARM
            if self.phase in {RoiPhase.NORMAL, RoiPhase.SUSPECT}:
                if self.empty_since_ms is None:
                    self.empty_since_ms = observation.timestamp_ms
                self.phase = RoiPhase.SUSPECT
                duration = observation.timestamp_ms - self.empty_since_ms
                cooldown_elapsed = (
                    self.last_alarm_closed_ms is None
                    or observation.timestamp_ms - self.last_alarm_closed_ms
                    >= self.policy.alarm_cooldown_ms
                )
                if duration >= self.policy.confirm_ms and cooldown_elapsed:
                    return self._open_alarm(observation, model_version, config_hash)
            return None

        if status is RoiStatus.OCCUPIED:
            if self.phase is RoiPhase.ALARM or self.phase is RoiPhase.RECOVERING:
                if self.occupied_since_ms is None:
                    self.occupied_since_ms = observation.timestamp_ms
                self.phase = RoiPhase.RECOVERING
                if (
                    observation.timestamp_ms - self.occupied_since_ms
                    >= self.policy.recover_ms
                ):
                    return self._close_alarm(observation, model_version, config_hash)
                return None
            self.phase = RoiPhase.NORMAL
            self.empty_since_ms = None
            self.occupied_since_ms = None
            return None

        raise ValueError(f"unsupported observation status: {status}")
