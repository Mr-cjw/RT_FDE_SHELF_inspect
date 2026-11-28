from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from shelf_inspect.ops_agent.container_hook import (
    ContainerUpdateError,
    ContainerUpdateHook,
    _read_env,
)


class RecordingRunner:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")


def _prepare_release(tmp_path: Path, version: str, tag: str) -> Path:
    release = tmp_path / f"release-{version}"
    (release / "images").mkdir(parents=True)
    (release / "config").mkdir()
    (release / "weights").mkdir()
    (release / "images" / "image.tar").write_bytes(b"image")
    (release / "release.env").write_text(f"SHELF_IMAGE_TAG={tag}\nSHELF_SIGNED=1\n")
    return release


def test_container_hook_loads_image_switches_env_and_rolls_back(tmp_path: Path) -> None:
    install = tmp_path / "install"
    (install / "docker").mkdir(parents=True)
    compose = install / "docker" / "docker-compose.yml"
    compose.write_text("services: {}\n")
    env = install / ".env"
    env.write_text(
        "SHELF_IMAGE_TAG=old\n"
        "SHELF_API_TOKEN=secret\n"
        "SHELF_CONFIG_DIR=../config\n"
        "SHELF_WEIGHTS_DIR=../weights\n"
    )
    release = _prepare_release(tmp_path, "2.0.0", "new")
    runner = RecordingRunner()
    hook = ContainerUpdateHook(
        install_dir=install,
        health_url="http://test/readyz",
        runner=runner,
        health_checker=lambda _url, _token: True,
    )
    result = hook.apply(release, "2.0.0")
    assert result["status"] == "applied"
    updated = _read_env(env)
    assert updated["SHELF_IMAGE_TAG"] == "new"
    assert updated["SHELF_API_TOKEN"] == "secret"
    assert updated["SHELF_CONFIG_DIR"] == str(release / "config")
    assert updated["SHELF_WEIGHTS_DIR"] == str(release / "weights")
    assert any(command[1:3] == ["load", "-i"] for command in runner.commands)
    assert any("--force-recreate" in command for command in runner.commands)
    assert hook.backup_env.is_file()
    assert _read_env(hook.backup_env)["SHELF_IMAGE_TAG"] == "old"

    rollback = hook.rollback(release, "2.0.0")
    assert rollback["status"] == "rolled_back"
    restored = _read_env(env)
    assert restored["SHELF_IMAGE_TAG"] == "old"
    assert restored["SHELF_CONFIG_DIR"] == "../config"
    assert sum("--force-recreate" in command for command in runner.commands) == 2


def test_container_hook_rejects_release_without_image(tmp_path: Path) -> None:
    install = tmp_path / "install"
    install.mkdir()
    (install / ".env").write_text("SHELF_IMAGE_TAG=old\n")
    release = tmp_path / "release"
    (release / "config").mkdir(parents=True)
    (release / "weights").mkdir()
    (release / "images").mkdir()
    (release / "release.env").write_text("SHELF_IMAGE_TAG=new\n")
    runner = RecordingRunner()
    hook = ContainerUpdateHook(
        install,
        "http://test/readyz",
        runner=runner,
        health_checker=lambda _url, _token: True,
    )
    with pytest.raises(ContainerUpdateError, match="images"):
        hook.apply(release, "2.0.0")
