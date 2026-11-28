from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """Raised when a site configuration is invalid or incomplete."""


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True)
class RoiConfig:
    camera_id: str
    id: str
    name: str
    polygon: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class CameraSourceConfig:
    type: str
    uri: str
    reconnect_delay_ms: int


@dataclass(frozen=True)
class CameraConfig:
    id: str
    name: str
    enabled: bool
    source: CameraSourceConfig
    fps: float
    width: int
    height: int
    rois: tuple[RoiConfig, ...]


@dataclass(frozen=True)
class AlarmPolicy:
    confirm_ms: int
    recover_ms: int
    alarm_cooldown_ms: int
    min_confidence: float
    unknown_reset_ms: int


@dataclass(frozen=True)
class AlarmConfig:
    defaults: AlarmPolicy
    overrides: Mapping[str, AlarmPolicy] = field(default_factory=dict)

    def for_roi(self, camera_id: str, roi_id: str) -> AlarmPolicy:
        return self.overrides.get(f"{camera_id}/{roi_id}", self.defaults)


@dataclass(frozen=True)
class MqttConfig:
    enabled: bool
    host: str
    port: int
    client_id: str
    username: str | None
    password: str | None
    topic_prefix: str
    summary_topic: str
    qos: int
    publish_timeout_ms: int
    outbox_ttl_ms: int
    outbox_retention_ms: int
    tls_enabled: bool
    ca_certs: str
    certfile: str
    keyfile: str
    tls_insecure: bool


@dataclass(frozen=True)
class InputConfig:
    width: int
    height: int
    layout: str
    color_order: str
    scale: float
    mean: tuple[float, ...]
    std: tuple[float, ...]


@dataclass(frozen=True)
class PostprocessConfig:
    confidence_threshold: float
    iou_threshold: float
    max_detections: int


@dataclass(frozen=True)
class BackendConfig:
    backend_type: str
    model_path: str
    manifest_path: str
    model_version: str
    device_id: str
    class_names: tuple[str, ...]
    input: InputConfig
    postprocess: PostprocessConfig
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SchedulerConfig:
    npu_load_threshold: float
    memory_threshold: float
    disk_threshold: float
    high_priority_queue_size: int
    low_priority_queue_size: int
    camera_queue_size: int
    resource_probe_interval_ms: int
    high_priority_tasks: tuple[str, ...]
    low_priority_tasks: tuple[str, ...]


@dataclass(frozen=True)
class ApiConfig:
    host: str
    port: int
    token_env: str


@dataclass(frozen=True)
class RuntimeConfig:
    heartbeat_timeout_ms: int
    outbox_interval_ms: int
    config_reload_interval_ms: int


@dataclass(frozen=True)
class ScreenshotConfig:
    enabled: bool
    jpeg_quality: int
    max_age_ms: int
    max_bytes: int


@dataclass(frozen=True)
class AppConfig:
    site_id: str
    data_dir: Path
    api: ApiConfig
    runtime: RuntimeConfig
    screenshot: ScreenshotConfig


@dataclass(frozen=True)
class OpsConfig:
    state_dir: Path
    allowed_release_hosts: tuple[str, ...]
    require_signed_release: bool
    healthcheck_timeout_ms: int


@dataclass(frozen=True)
class ConfigBundle:
    root_dir: Path
    config_dir: Path
    app: AppConfig
    cameras: tuple[CameraConfig, ...]
    alarm: AlarmConfig
    mqtt: MqttConfig
    backend: BackendConfig
    scheduler: SchedulerConfig
    ops: OpsConfig
    config_hash: str
    profile: str | None = None


def _substitute_env(value: Any) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise ConfigError(f"environment variable {name} is required")
            return os.environ[name]

        return _ENV_PATTERN.sub(replace, value)
    if isinstance(value, list):
        return [_substitute_env(item) for item in value]
    if isinstance(value, dict):
        return {key: _substitute_env(item) for key, item in value.items()}
    return value


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config root must be an object: {path}")
    return _substitute_env(raw)


def _require(mapping: Mapping[str, Any], key: str, path: str) -> Any:
    if key not in mapping:
        raise ConfigError(f"missing {path}.{key}")
    return mapping[key]


def _positive_int(value: Any, path: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{path} must be a positive integer")
    return value


def _ratio(value: Any, path: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
        raise ConfigError(f"{path} must be between 0 and 1")
    return float(value)


def _parse_policy(raw: Mapping[str, Any], path: str) -> AlarmPolicy:
    return AlarmPolicy(
        confirm_ms=_positive_int(_require(raw, "confirm_ms", path), f"{path}.confirm_ms"),
        recover_ms=_positive_int(_require(raw, "recover_ms", path), f"{path}.recover_ms"),
        alarm_cooldown_ms=_positive_int(
            _require(raw, "alarm_cooldown_ms", path), f"{path}.alarm_cooldown_ms"
        ),
        min_confidence=_ratio(
            _require(raw, "min_confidence", path), f"{path}.min_confidence"
        ),
        unknown_reset_ms=_positive_int(
            _require(raw, "unknown_reset_ms", path), f"{path}.unknown_reset_ms"
        ),
    )


def _merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _parse_cameras(raw: Mapping[str, Any]) -> tuple[CameraConfig, ...]:
    cameras_raw = _require(raw, "cameras", "camera_config")
    if not isinstance(cameras_raw, list) or not cameras_raw:
        raise ConfigError("camera_config.cameras must be a non-empty list")
    cameras: list[CameraConfig] = []
    seen_camera_ids: set[str] = set()
    for index, camera_raw in enumerate(cameras_raw):
        path = f"camera_config.cameras[{index}]"
        if not isinstance(camera_raw, dict):
            raise ConfigError(f"{path} must be an object")
        camera_id = str(_require(camera_raw, "id", path))
        if camera_id in seen_camera_ids:
            raise ConfigError(f"duplicate camera id: {camera_id}")
        seen_camera_ids.add(camera_id)
        source_raw = _require(camera_raw, "source", path)
        if not isinstance(source_raw, dict):
            raise ConfigError(f"{path}.source must be an object")
        source = CameraSourceConfig(
            type=str(_require(source_raw, "type", f"{path}.source")),
            uri=str(_require(source_raw, "uri", f"{path}.source")),
            reconnect_delay_ms=_positive_int(
                source_raw.get("reconnect_delay_ms", 3000),
                f"{path}.source.reconnect_delay_ms",
            ),
        )
        if source.type not in {"mock", "rtsp", "usb", "file"}:
            raise ConfigError(f"{path}.source.type must be mock, rtsp, usb or file")
        rois_raw = _require(camera_raw, "rois", path)
        if not isinstance(rois_raw, list) or not rois_raw:
            raise ConfigError(f"{path}.rois must be a non-empty list")
        rois: list[RoiConfig] = []
        seen_roi_ids: set[str] = set()
        for roi_index, roi_raw in enumerate(rois_raw):
            roi_path = f"{path}.rois[{roi_index}]"
            if not isinstance(roi_raw, dict):
                raise ConfigError(f"{roi_path} must be an object")
            roi_id = str(_require(roi_raw, "id", roi_path))
            if roi_id in seen_roi_ids:
                raise ConfigError(f"duplicate roi id {roi_id} in {camera_id}")
            seen_roi_ids.add(roi_id)
            polygon_raw = _require(roi_raw, "polygon", roi_path)
            if not isinstance(polygon_raw, list) or len(polygon_raw) < 3:
                raise ConfigError(f"{roi_path}.polygon must contain at least three points")
            polygon: list[tuple[float, float]] = []
            for point_index, point in enumerate(polygon_raw):
                if (
                    not isinstance(point, list)
                    or len(point) != 2
                    or not all(
                        isinstance(v, (int, float)) and not isinstance(v, bool)
                        for v in point
                    )
                ):
                    raise ConfigError(f"{roi_path}.polygon[{point_index}] must be [x, y]")
                x, y = float(point[0]), float(point[1])
                if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                    raise ConfigError(
                        f"{roi_path}.polygon[{point_index}] must use normalized coordinates"
                    )
                polygon.append((x, y))
            rois.append(
                RoiConfig(
                    camera_id=camera_id,
                    id=roi_id,
                    name=str(roi_raw.get("name", roi_id)),
                    polygon=tuple(polygon),
                )
            )
        fps = float(_require(camera_raw, "fps", path))
        if fps <= 0:
            raise ConfigError(f"{path}.fps must be positive")
        cameras.append(
            CameraConfig(
                id=camera_id,
                name=str(camera_raw.get("name", camera_id)),
                enabled=bool(camera_raw.get("enabled", True)),
                source=source,
                fps=fps,
                width=_positive_int(_require(camera_raw, "width", path), f"{path}.width"),
                height=_positive_int(_require(camera_raw, "height", path), f"{path}.height"),
                rois=tuple(rois),
            )
        )
    return tuple(cameras)


def load_config_bundle(config_dir: str | Path, profile: str | None = None) -> ConfigBundle:
    config_path = Path(config_dir).resolve()
    if not config_path.is_dir():
        raise ConfigError(f"config directory does not exist: {config_path}")
    app_raw = _load_json(config_path / "app_config.json")
    camera_raw = _load_json(config_path / "camera_config.json")
    alarm_raw = _load_json(config_path / "alarm_config.json")
    mqtt_raw = _load_json(config_path / "mqtt_config.json")
    backend_raw = _load_json(config_path / "backend_config.json")
    scheduler_raw = _load_json(config_path / "scheduler_config.json")
    ops_raw = _load_json(config_path / "ops_config.json")

    if profile:
        profile_raw = _load_json(config_path / "profiles" / f"{profile}.json")
        backend_raw = _merge(backend_raw, profile_raw)

    root_dir = config_path.parent
    data_dir = (root_dir / str(_require(app_raw, "data_dir", "app_config"))).resolve()
    api_raw = _require(app_raw, "api", "app_config")
    runtime_raw = _require(app_raw, "runtime", "app_config")
    screenshot_raw = _require(app_raw, "screenshot", "app_config")
    if not isinstance(api_raw, dict) or not isinstance(runtime_raw, dict):
        raise ConfigError("app_config.api and app_config.runtime must be objects")
    if not isinstance(screenshot_raw, dict):
        raise ConfigError("app_config.screenshot must be an object")
    jpeg_quality = _positive_int(
        screenshot_raw.get("jpeg_quality", 85), "app_config.screenshot.jpeg_quality"
    )
    if jpeg_quality > 100:
        raise ConfigError("app_config.screenshot.jpeg_quality must be <= 100")

    defaults_raw = _require(alarm_raw, "defaults", "alarm_config")
    if not isinstance(defaults_raw, dict):
        raise ConfigError("alarm_config.defaults must be an object")
    overrides_raw = alarm_raw.get("overrides", {})
    if not isinstance(overrides_raw, dict):
        raise ConfigError("alarm_config.overrides must be an object")
    overrides: dict[str, AlarmPolicy] = {}
    for key, value in overrides_raw.items():
        if not isinstance(value, dict):
            raise ConfigError(f"alarm_config.overrides.{key} must be an object")
        overrides[str(key)] = _parse_policy(
            _merge(defaults_raw, value),
            f"alarm_config.overrides.{key}",
        )

    input_raw = _require(backend_raw, "input", "backend_config")
    post_raw = _require(backend_raw, "postprocess", "backend_config")
    if not isinstance(input_raw, dict) or not isinstance(post_raw, dict):
        raise ConfigError("backend_config.input and backend_config.postprocess must be objects")
    class_names = _require(backend_raw, "class_names", "backend_config")
    if not isinstance(class_names, list) or not class_names:
        raise ConfigError("backend_config.class_names must be a non-empty list")

    model_path_raw = str(backend_raw.get("model_path", ""))
    manifest_path_raw = str(backend_raw.get("manifest_path", ""))
    model_path = (
        str((root_dir / model_path_raw).resolve()) if model_path_raw else ""
    )
    manifest_path = (
        str((root_dir / manifest_path_raw).resolve()) if manifest_path_raw else ""
    )
    backend = BackendConfig(
        backend_type=str(_require(backend_raw, "backend_type", "backend_config")),
        model_path=model_path,
        manifest_path=manifest_path,
        model_version=str(backend_raw.get("model_version", "unversioned")),
        device_id=str(backend_raw.get("device_id", "auto")),
        class_names=tuple(str(name) for name in class_names),
        input=InputConfig(
            width=_positive_int(_require(input_raw, "width", "backend_config.input"), "input.width"),
            height=_positive_int(
                _require(input_raw, "height", "backend_config.input"), "input.height"
            ),
            layout=str(input_raw.get("layout", "nchw")),
            color_order=str(input_raw.get("color_order", "rgb")),
            scale=float(input_raw.get("scale", 1.0 / 255.0)),
            mean=tuple(float(v) for v in input_raw.get("mean", [0, 0, 0])),
            std=tuple(float(v) for v in input_raw.get("std", [1, 1, 1])),
        ),
        postprocess=PostprocessConfig(
            confidence_threshold=_ratio(
                post_raw.get("confidence_threshold", 0.35),
                "backend_config.postprocess.confidence_threshold",
            ),
            iou_threshold=_ratio(
                post_raw.get("iou_threshold", 0.45),
                "backend_config.postprocess.iou_threshold",
            ),
            max_detections=_positive_int(
                post_raw.get("max_detections", 100),
                "backend_config.postprocess.max_detections",
            ),
        ),
        options=dict(backend_raw.get("options", {})),
    )

    scheduler = SchedulerConfig(
        npu_load_threshold=_ratio(
            scheduler_raw.get("npu_load_threshold", 0.85),
            "scheduler_config.npu_load_threshold",
        ),
        memory_threshold=_ratio(
            scheduler_raw.get("memory_threshold", 0.9),
            "scheduler_config.memory_threshold",
        ),
        disk_threshold=_ratio(
            scheduler_raw.get("disk_threshold", 0.9),
            "scheduler_config.disk_threshold",
        ),
        high_priority_queue_size=_positive_int(
            scheduler_raw.get("high_priority_queue_size", 64),
            "scheduler_config.high_priority_queue_size",
        ),
        low_priority_queue_size=_positive_int(
            scheduler_raw.get("low_priority_queue_size", 16),
            "scheduler_config.low_priority_queue_size",
        ),
        camera_queue_size=_positive_int(
            scheduler_raw.get("camera_queue_size", 2),
            "scheduler_config.camera_queue_size",
        ),
        resource_probe_interval_ms=_positive_int(
            scheduler_raw.get("resource_probe_interval_ms", 1000),
            "scheduler_config.resource_probe_interval_ms",
        ),
        high_priority_tasks=tuple(scheduler_raw.get("high_priority_tasks", ["yolo_detect"])),
        low_priority_tasks=tuple(
            scheduler_raw.get("low_priority_tasks", ["vlm_report", "hard_sample_filter"])
        ),
    )

    site_id = str(_require(app_raw, "site_id", "app_config"))
    username = mqtt_raw.get("username")
    if username is None and mqtt_raw.get("username_env"):
        username = os.environ.get(str(mqtt_raw["username_env"]))
    password = mqtt_raw.get("password")
    if password is None and mqtt_raw.get("password_env"):
        password = os.environ.get(str(mqtt_raw["password_env"]))
    topic_prefix = str(mqtt_raw.get("topic_prefix", f"shelf/{site_id}"))
    summary_topic = str(mqtt_raw.get("summary_topic") or f"{topic_prefix}/summary")
    tls_enabled = bool(mqtt_raw.get("tls_enabled", False))
    tls_paths: dict[str, str] = {}
    for path_field in ("ca_certs", "certfile", "keyfile"):
        raw = str(mqtt_raw.get(path_field, ""))
        tls_paths[path_field] = str((root_dir / raw).resolve()) if raw else ""
    if bool(tls_paths["certfile"]) != bool(tls_paths["keyfile"]):
        raise ConfigError("mqtt certfile and keyfile must be configured together")
    if tls_enabled:
        for path_field, path in tls_paths.items():
            if path and not Path(path).is_file():
                raise ConfigError(f"mqtt {path_field} file does not exist: {path}")
    mqtt = MqttConfig(
        enabled=bool(_require(mqtt_raw, "enabled", "mqtt_config")),
        host=str(_require(mqtt_raw, "host", "mqtt_config")),
        port=_positive_int(_require(mqtt_raw, "port", "mqtt_config"), "mqtt.port"),
        client_id=str(_require(mqtt_raw, "client_id", "mqtt_config")),
        username=username,
        password=password,
        topic_prefix=topic_prefix,
        summary_topic=summary_topic,
        qos=int(mqtt_raw.get("qos", 1)),
        publish_timeout_ms=_positive_int(
            mqtt_raw.get("publish_timeout_ms", 3000), "mqtt.publish_timeout_ms"
        ),
        outbox_ttl_ms=_positive_int(
            mqtt_raw.get("outbox_ttl_ms", 600000), "mqtt.outbox_ttl_ms"
        ),
        outbox_retention_ms=_positive_int(
            mqtt_raw.get("outbox_retention_ms", 604800000),
            "mqtt.outbox_retention_ms",
        ),
        tls_enabled=tls_enabled,
        ca_certs=tls_paths["ca_certs"],
        certfile=tls_paths["certfile"],
        keyfile=tls_paths["keyfile"],
        tls_insecure=bool(mqtt_raw.get("tls_insecure", False)),
    )
    if mqtt.qos not in {0, 1, 2}:
        raise ConfigError("mqtt.qos must be 0, 1 or 2")

    ops = OpsConfig(
        state_dir=(root_dir / str(ops_raw.get("state_dir", "./data/ops"))).resolve(),
        allowed_release_hosts=tuple(ops_raw.get("allowed_release_hosts", [])),
        require_signed_release=bool(ops_raw.get("require_signed_release", True)),
        healthcheck_timeout_ms=_positive_int(
            ops_raw.get("healthcheck_timeout_ms", 120000),
            "ops.healthcheck_timeout_ms",
        ),
    )

    camera_configs = _parse_cameras(camera_raw)
    raw_files: Iterable[tuple[str, Mapping[str, Any]]] = (
        ("app", app_raw),
        ("camera", camera_raw),
        ("alarm", alarm_raw),
        ("mqtt", mqtt_raw),
        ("backend", backend_raw),
        ("scheduler", scheduler_raw),
        ("ops", ops_raw),
    )
    digest = hashlib.sha256()
    for name, raw in raw_files:
        digest.update(name.encode("utf-8"))
        digest.update(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode("utf-8"))

    return ConfigBundle(
        root_dir=root_dir,
        config_dir=config_path,
        app=AppConfig(
            site_id=site_id,
            data_dir=data_dir,
            api=ApiConfig(
                host=str(api_raw.get("host", "127.0.0.1")),
                port=_positive_int(api_raw.get("port", 8080), "app_config.api.port"),
                token_env=str(api_raw.get("token_env", "SHELF_API_TOKEN")),
            ),
            runtime=RuntimeConfig(
                heartbeat_timeout_ms=_positive_int(
                    runtime_raw.get("heartbeat_timeout_ms", 15000),
                    "app_config.runtime.heartbeat_timeout_ms",
                ),
                outbox_interval_ms=_positive_int(
                    runtime_raw.get("outbox_interval_ms", 2000),
                    "app_config.runtime.outbox_interval_ms",
                ),
                config_reload_interval_ms=_positive_int(
                    runtime_raw.get("config_reload_interval_ms", 5000),
                    "app_config.runtime.config_reload_interval_ms",
                ),
            ),
            screenshot=ScreenshotConfig(
                enabled=bool(screenshot_raw.get("enabled", True)),
                jpeg_quality=jpeg_quality,
                max_age_ms=_positive_int(
                    screenshot_raw.get("max_age_ms", 604800000),
                    "app_config.screenshot.max_age_ms",
                ),
                max_bytes=_positive_int(
                    screenshot_raw.get("max_bytes", 1073741824),
                    "app_config.screenshot.max_bytes",
                ),
            ),
        ),
        cameras=camera_configs,
        alarm=AlarmConfig(
            defaults=_parse_policy(defaults_raw, "alarm_config.defaults"),
            overrides=overrides,
        ),
        mqtt=mqtt,
        backend=backend,
        scheduler=scheduler,
        ops=ops,
        config_hash=digest.hexdigest()[:16],
        profile=profile,
    )
