from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Callable
from typing import Any

from shelf_inspect.ops_agent.update_agent import DeviceUpdateAgent

from .client import ControlPlaneClient

logger = logging.getLogger(__name__)


class UpdateAgentRunner:
    """Periodic control-plane polling and update application."""

    def __init__(
        self,
        client: ControlPlaneClient,
        updater: DeviceUpdateAgent,
        current_version: str,
        healthcheck_command: str | list[str],
        rollback_command: str | list[str] | None = None,
        health_provider: Callable[[], dict[str, Any]] | None = None,
        interval_sec: float = 60.0,
        jitter_sec: float = 5.0,
        max_backoff_sec: float = 900.0,
        stop_event: threading.Event | None = None,
        sleep: Callable[[float], bool] | None = None,
        random_uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.client = client
        self.updater = updater
        self.current_version = current_version
        self.healthcheck_command = healthcheck_command
        self.rollback_command = rollback_command
        self.health_provider = health_provider or (lambda: {"ready": True})
        self.interval_sec = interval_sec
        self.jitter_sec = jitter_sec
        self.max_backoff_sec = max_backoff_sec
        self.stop_event = stop_event or threading.Event()
        self.sleep = sleep or self.stop_event.wait
        self.random_uniform = random_uniform
        state_file = self.updater.root / "state.json"
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                self.current_version = str(state.get("version") or current_version)
            except (OSError, json.JSONDecodeError):
                pass

    def check_once(self) -> dict[str, Any]:
        response = self.client.check_update(
            current_version=self.current_version,
            health=self.health_provider(),
        )
        update = response.get("update")
        if not update:
            return {
                "status": "up_to_date",
                "version": self.current_version,
                "device": response.get("device"),
            }
        outcome = self.updater.apply(
            update,
            healthcheck_command=self.healthcheck_command,
            rollback_command=self.rollback_command,
        )
        self.current_version = outcome.version
        self.client.heartbeat(
            self.current_version,
            {"ready": True, "update": "applied"},
        )
        return {
            "status": "applied",
            "version": outcome.version,
            "previous_version": outcome.previous_version,
            "release_dir": str(outcome.release_dir),
        }

    def run_forever(self) -> None:
        backoff = self.interval_sec
        while not self.stop_event.is_set():
            try:
                result = self.check_once()
                logger.info("update agent cycle: %s", result)
                backoff = self.interval_sec
            except Exception:
                logger.exception("update agent cycle failed")
                backoff = min(self.max_backoff_sec, max(self.interval_sec, backoff * 2))
            delay = backoff + self.random_uniform(0.0, max(self.jitter_sec, 0.0))
            if self.sleep(delay):
                break


__all__ = ["UpdateAgentRunner"]
