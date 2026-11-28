from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from shelf_inspect.api.server import ApiServer
from shelf_inspect.config import load_config_bundle
from shelf_inspect.models import ResourceSnapshot
from shelf_inspect.storage.sqlite_store import SqliteStore
from shelf_inspect.vlm_agent.agent import VlmReviewAgent, VlmTask, VlmTaskKind


class FakeVlm:
    def run(self, task: VlmTask) -> str:
        return json.dumps(
            {
                "summary": "shelf appears empty",
                "confidence": 0.72,
                "needs_human_review": True,
            }
        )


def test_api_requires_token(config_dir: Path, tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    server = ApiServer(store, "127.0.0.1", 0, "secret", lambda: {"ready": True})
    try:
        server.start()
        host, port = server.address
        with urllib.request.urlopen(f"http://{host}:{port}/", timeout=2) as response:
            dashboard = response.read().decode("utf-8")
        assert "Shelf Inspection" in dashboard
        url = f"http://{host}:{port}/api/v1/incidents"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(url, timeout=2)
        assert exc.value.code == 401
        request = urllib.request.Request(url, headers={"Authorization": "Bearer secret"})
        with urllib.request.urlopen(request, timeout=2) as response:
            body = json.loads(response.read())
        assert body == {"items": []}
    finally:
        server.stop()
        store.close()


def test_vlm_output_is_validated(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    from shelf_inspect.scheduler.admission import AdmissionController

    agent = VlmReviewAgent(FakeVlm(), AdmissionController(bundle.scheduler))
    result = agent.review(
        VlmTask(task_id="t1", kind=VlmTaskKind.HARD_SAMPLE_REVIEW, image_uri="file:///tmp/x.jpg"),
        ResourceSnapshot(npu_util=0.2, memory_util=0.3, disk_util=0.3),
    )
    assert result is not None
    assert result.needs_human_review
    assert result.confidence == 0.72
