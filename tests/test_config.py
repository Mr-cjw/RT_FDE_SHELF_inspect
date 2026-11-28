from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from shelf_inspect.config import ConfigError, load_config_bundle


def test_default_config_loads(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir)
    assert bundle.app.site_id == "demo-store-001"
    assert bundle.backend.backend_type == "mock"
    assert len(bundle.cameras) == 1
    assert len(bundle.cameras[0].rois) == 2
    policy = bundle.alarm.for_roi("cam-01", "roi-a1")
    assert policy.confirm_ms == 4000
    assert policy.recover_ms == 3000
    assert bundle.app.screenshot.enabled is True
    assert bundle.app.screenshot.jpeg_quality == 85
    assert bundle.app.runtime.config_reload_interval_ms == 5000
    assert bundle.config_dir == config_dir.resolve()
    assert bundle.scheduler.camera_queue_size == 2
    assert bundle.scheduler.resource_probe_interval_ms == 1000
    assert bundle.mqtt.summary_topic.endswith("/summary")
    assert bundle.mqtt.outbox_ttl_ms == 600000
    assert bundle.mqtt.outbox_retention_ms == 604800000
    assert bundle.mqtt.tls_enabled is False
    assert len(bundle.config_hash) == 16


def test_profile_overrides_backend(config_dir: Path) -> None:
    bundle = load_config_bundle(config_dir, profile="rk3588")
    assert bundle.profile == "rk3588"
    assert bundle.backend.backend_type == "rknn"
    assert bundle.backend.model_path.endswith("shelf.rknn")
    assert bundle.backend.manifest_path.endswith("shelf-model.json")
    assert bundle.backend.options["strict_manifest"] is True


def test_duplicate_camera_rejected(config_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "config"
    shutil.copytree(config_dir, target)
    camera_file = target / "camera_config.json"
    raw = json.loads(camera_file.read_text(encoding="utf-8"))
    raw["cameras"].append(raw["cameras"][0])
    camera_file.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate camera id"):
        load_config_bundle(target)


def test_checked_in_configs_match_schemas(config_dir: Path) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    for name in (
        "app_config",
        "camera_config",
        "alarm_config",
        "mqtt_config",
        "backend_config",
        "scheduler_config",
        "ops_config",
    ):
        raw = json.loads((config_dir / f"{name}.json").read_text(encoding="utf-8"))
        schema = json.loads(
            (config_dir / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8")
        )
        jsonschema.validate(raw, schema)


def test_model_manifest_example_matches_schema(config_dir: Path) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    root = config_dir.parent
    raw = json.loads((root / "weights" / "model_manifest.example.json").read_text(encoding="utf-8"))
    schema = json.loads(
        (config_dir / "schemas" / "model_manifest.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(raw, schema)


def test_mqtt_tls_paths_are_resolved_and_validated(config_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "config"
    shutil.copytree(config_dir, target)
    for name in ("ca.crt", "client.crt", "client.key"):
        (tmp_path / name).write_text("test", encoding="utf-8")
    mqtt_file = target / "mqtt_config.json"
    raw = json.loads(mqtt_file.read_text(encoding="utf-8"))
    raw.update(
        {
            "tls_enabled": True,
            "ca_certs": "./ca.crt",
            "certfile": "./client.crt",
            "keyfile": "./client.key",
        }
    )
    mqtt_file.write_text(json.dumps(raw), encoding="utf-8")
    bundle = load_config_bundle(target)
    assert bundle.mqtt.tls_enabled is True
    assert bundle.mqtt.ca_certs == str((tmp_path / "ca.crt").resolve())
    assert bundle.mqtt.certfile.endswith("client.crt")


def test_mqtt_client_cert_requires_key(config_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "config"
    shutil.copytree(config_dir, target)
    (tmp_path / "ca.crt").write_text("test", encoding="utf-8")
    (tmp_path / "client.crt").write_text("test", encoding="utf-8")
    mqtt_file = target / "mqtt_config.json"
    raw = json.loads(mqtt_file.read_text(encoding="utf-8"))
    raw.update(
        {
            "tls_enabled": True,
            "ca_certs": "./ca.crt",
            "certfile": "./client.crt",
            "keyfile": "",
        }
    )
    mqtt_file.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="certfile and keyfile"):
        load_config_bundle(target)
