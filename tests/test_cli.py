from __future__ import annotations

import json
from pathlib import Path

from shelf_inspect.cli import main


def test_demo_cli_emits_opened_and_resolved(config_dir: Path, capsys) -> None:
    code = main(["demo", "--config", str(config_dir)])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert [event["event_type"] for event in output["events"]] == [
        "incident_opened",
        "incident_resolved",
    ]


def test_check_cli(config_dir: Path, capsys) -> None:
    assert main(["check", "--config", str(config_dir)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True
    assert output["backend"] == "mock"
