from __future__ import annotations

import json
import urllib.request
from typing import Any


class ControlPlaneClient:
    def __init__(self, base_url: str, device_token: str, timeout_sec: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.device_token = device_token
        self.timeout_sec = timeout_sec

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.device_token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
            return json.loads(response.read())

    def heartbeat(
        self,
        current_version: str | None,
        health: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/device/heartbeat",
            {"current_version": current_version, "health": health or {}},
        )

    def check_update(
        self,
        current_version: str | None,
        health: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.heartbeat(current_version=current_version, health=health)
