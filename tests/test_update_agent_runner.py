from __future__ import annotations

import threading
from pathlib import Path

from shelf_inspect.control_plane.agent import UpdateAgentRunner
from shelf_inspect.ops_agent.update_agent import UpdateOutcome


class FakeClient:
    def __init__(self) -> None:
        self.heartbeats: list[tuple[str | None, dict]] = []
        self.update = {
            "release_version": "2.0.0",
            "download_url": "http://example.invalid/release.tar.gz",
            "manifest": {"version": "2.0.0"},
        }

    def check_update(self, current_version: str | None, health: dict) -> dict:
        return {"device": {"current_version": current_version}, "update": self.update}

    def heartbeat(self, current_version: str | None, health: dict) -> dict:
        self.heartbeats.append((current_version, health))
        return {}


class FakeUpdater:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.applied: list[dict] = []

    def apply(self, update: dict, healthcheck_command, rollback_command=None):
        self.applied.append(update)
        return UpdateOutcome(
            status="applied",
            version=update["release_version"],
            release_dir=self.root / "releases" / update["release_version"],
            previous_version="1.0.0",
        )


def test_runner_applies_update_and_reports_new_version(tmp_path: Path) -> None:
    client = FakeClient()
    updater = FakeUpdater(tmp_path)
    runner = UpdateAgentRunner(
        client=client,
        updater=updater,  # type: ignore[arg-type]
        current_version="1.0.0",
        healthcheck_command=["/bin/true"],
        health_provider=lambda: {"ready": True, "frames": 10},
    )
    result = runner.check_once()
    assert result["status"] == "applied"
    assert runner.current_version == "2.0.0"
    assert updater.applied[0]["release_version"] == "2.0.0"
    assert client.heartbeats == [("2.0.0", {"ready": True, "update": "applied"})]


def test_runner_reports_up_to_date(tmp_path: Path) -> None:
    client = FakeClient()
    client.update = None
    runner = UpdateAgentRunner(
        client=client,
        updater=FakeUpdater(tmp_path),  # type: ignore[arg-type]
        current_version="1.0.0",
        healthcheck_command=["/bin/true"],
    )
    assert runner.check_once()["status"] == "up_to_date"


def test_runner_forever_stops_after_one_cycle(tmp_path: Path) -> None:
    client = FakeClient()
    client.update = None
    slept: list[float] = []

    def sleep(seconds: float) -> bool:
        slept.append(seconds)
        return True  # request stop

    runner = UpdateAgentRunner(
        client=client,
        updater=FakeUpdater(tmp_path),  # type: ignore[arg-type]
        current_version="1.0.0",
        healthcheck_command=["/bin/true"],
        interval_sec=10,
        jitter_sec=2,
        stop_event=threading.Event(),
        sleep=sleep,
        random_uniform=lambda _low, _high: 1.0,
    )
    runner.run_forever()
    assert slept == [11.0]
