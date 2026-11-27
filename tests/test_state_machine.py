from __future__ import annotations

from shelf_inspect.config import AlarmPolicy
from shelf_inspect.detector.state_machine import RoiPhase, RoiStateMachine
from shelf_inspect.models import AlarmEventType, RoiObservation, RoiStatus

POLICY = AlarmPolicy(
    confirm_ms=3000,
    recover_ms=2000,
    alarm_cooldown_ms=10000,
    min_confidence=0.35,
    unknown_reset_ms=1000,
)


def observation(timestamp_ms: int, status: RoiStatus, confidence: float = 0.9) -> RoiObservation:
    return RoiObservation(
        camera_id="cam",
        roi_id="roi",
        timestamp_ms=timestamp_ms,
        status=status,
        confidence=confidence,
    )


def test_short_empty_gap_does_not_alarm() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    assert machine.update(observation(0, RoiStatus.EMPTY), "m", "c") is None
    assert machine.phase is RoiPhase.SUSPECT
    assert machine.update(observation(1000, RoiStatus.OCCUPIED), "m", "c") is None
    assert machine.phase is RoiPhase.NORMAL


def test_sustained_empty_opens_once_and_recovery_resolves() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    events = []
    for timestamp in (0, 1000, 2000, 3000):
        event = machine.update(observation(timestamp, RoiStatus.EMPTY), "m", "c")
        if event:
            events.append(event)
    assert len(events) == 1
    assert events[0].event_type is AlarmEventType.OPENED
    assert machine.phase is RoiPhase.ALARM

    for timestamp in (4000, 5000, 6000):
        assert machine.update(observation(timestamp, RoiStatus.EMPTY), "m", "c") is None
    assert machine.update(observation(7000, RoiStatus.OCCUPIED), "m", "c") is None
    resolved = machine.update(observation(9000, RoiStatus.OCCUPIED), "m", "c")
    assert resolved is not None
    assert resolved.event_type is AlarmEventType.RESOLVED
    assert resolved.incident_id == events[0].incident_id
    assert machine.phase is RoiPhase.NORMAL


def test_unknown_evidence_resets_suspicion() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    machine.update(observation(0, RoiStatus.EMPTY), "m", "c")
    machine.update(observation(500, RoiStatus.UNKNOWN), "m", "c")
    machine.update(observation(1600, RoiStatus.UNKNOWN), "m", "c")
    assert machine.phase is RoiPhase.NORMAL
    assert machine.empty_since_ms is None


def test_low_confidence_is_treated_as_unknown() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    event = machine.update(observation(0, RoiStatus.EMPTY, confidence=0.1), "m", "c")
    assert event is None
    assert machine.phase is RoiPhase.NORMAL


def test_alarm_cooldown_delays_reopen() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    first = []
    for timestamp in (0, 1000, 2000, 3000):
        event = machine.update(observation(timestamp, RoiStatus.EMPTY), "m", "c")
        if event:
            first.append(event)
    assert len(first) == 1
    for timestamp in (4000, 5000):
        assert machine.update(observation(timestamp, RoiStatus.OCCUPIED), "m", "c") is None
    resolved = machine.update(observation(6000, RoiStatus.OCCUPIED), "m", "c")
    assert resolved is not None
    # Re-enter empty immediately after recovery. Confirmation completes at
    # 10000, but the cooldown closes at 16000.
    assert machine.update(observation(7000, RoiStatus.EMPTY), "m", "c") is None
    assert machine.update(observation(10000, RoiStatus.EMPTY), "m", "c") is None
    assert machine.update(observation(15000, RoiStatus.EMPTY), "m", "c") is None
    reopened = machine.update(observation(16000, RoiStatus.EMPTY), "m", "c")
    assert reopened is not None
    assert reopened.event_type is AlarmEventType.OPENED


def test_unknown_gap_restarts_empty_confirmation() -> None:
    machine = RoiStateMachine("cam", "roi", POLICY)
    machine.update(observation(0, RoiStatus.EMPTY), "m", "c")
    machine.update(observation(2000, RoiStatus.EMPTY), "m", "c")
    machine.update(observation(2500, RoiStatus.UNKNOWN), "m", "c")
    # Confirmation restarts at 3000 rather than counting the 2500 unknown gap.
    assert machine.update(observation(3000, RoiStatus.EMPTY), "m", "c") is None
    assert machine.update(observation(5000, RoiStatus.EMPTY), "m", "c") is None
    assert machine.update(observation(6000, RoiStatus.EMPTY), "m", "c") is not None
