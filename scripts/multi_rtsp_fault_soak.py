#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from rtsp_e2e_soak import (  # noqa: E402
    SoakError,
    _container_rss_kb,
    _free_port,
    _http_json,
    _run,
    _start_broker,
    _start_rtsp_server,
    _stop_process,
    _wait_http,
    _write_json,
)


def _wait_file_lines(path: Path, count: int, timeout_sec: float) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if path.is_file():
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
            if len(lines) >= count:
                return
        time.sleep(0.5)
    raise SoakError(f"timed out waiting for {count} MQTT messages in {path}")


def _mqtt_messages(path: Path) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if not path.is_file():
        return messages
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            messages.append(value)
    return messages


def _start_subscriber(
    docker: str,
    broker: str,
    topic: str,
    count: int | None,
    output: Path,
    timeout_sec: int = 180,
) -> tuple[subprocess.Popen[str], IO[str]]:
    handle = output.open("w", encoding="utf-8")
    command = [
        docker,
        "exec",
        broker,
        "mosquitto_sub",
        "-h",
        "127.0.0.1",
        "-t",
        topic,
    ]
    if count is not None:
        command.extend(["-C", str(count)])
    command.extend(["-W", str(timeout_sec)])
    process = subprocess.Popen(
        command,
        stdout=handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return process, handle


def _wait_mqtt_cameras(
    path: Path,
    expected_cameras: set[str],
    timeout_sec: float,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        seen = {str(item.get("camera_id")) for item in _mqtt_messages(path)}
        if expected_cameras.issubset(seen):
            return
        time.sleep(0.5)
    seen = {str(item.get("camera_id")) for item in _mqtt_messages(path)}
    raise SoakError(f"MQTT messages did not cover all cameras: {sorted(seen)}")


def _db_query(path: Path, query: str, params: tuple[Any, ...] = ()) -> Any:
    with sqlite3.connect(path, timeout=10) as connection:
        return connection.execute(query, params).fetchone()


def _wait_db_value(
    path: Path,
    query: str,
    predicate: Any,
    timeout_sec: float,
    params: tuple[Any, ...] = (),
) -> Any:
    deadline = time.monotonic() + timeout_sec
    last: Any = None
    while time.monotonic() < deadline:
        try:
            row = _db_query(path, query, params)
            last = row[0] if row is not None else None
            if predicate(last):
                return last
        except (sqlite3.Error, OSError):
            pass
        time.sleep(0.5)
    raise SoakError(f"database condition timed out: query={query!r}, last={last!r}")


def _wait_port(host: str, port: int, timeout_sec: float) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise SoakError(f"port {host}:{port} did not become available")


def _write_multi_config(
    work: Path,
    *,
    rtsp_urls: list[str],
    api_port: int,
    mqtt_port: int,
    screenshot_quota_bytes: int,
) -> tuple[Path, Path, Path]:
    config_dir = work / "config"
    data_dir = work / "data"
    weights_dir = work / "weights"
    shutil.copytree(ROOT / "config", config_dir)
    data_dir.mkdir()
    shutil.copytree(ROOT / "weights", weights_dir)

    app_path = config_dir / "app_config.json"
    app = json.loads(app_path.read_text(encoding="utf-8"))
    app["data_dir"] = "/app/data"
    app["api"]["host"] = "127.0.0.1"
    app["api"]["port"] = api_port
    app["runtime"]["heartbeat_timeout_ms"] = 5000
    app["runtime"]["outbox_interval_ms"] = 1000
    app["runtime"]["config_reload_interval_ms"] = 600000
    app["screenshot"]["enabled"] = True
    app["screenshot"]["max_bytes"] = screenshot_quota_bytes
    app_path.write_text(json.dumps(app, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    camera_path = config_dir / "camera_config.json"
    camera_config = json.loads(camera_path.read_text(encoding="utf-8"))
    template = camera_config["cameras"][0]
    cameras: list[dict[str, Any]] = []
    for index, rtsp_url in enumerate(rtsp_urls, start=1):
        camera = copy.deepcopy(template)
        camera["id"] = f"cam-{index:02d}"
        camera["name"] = f"Synthetic Shelf Camera {index}"
        camera["source"] = {
            "type": "rtsp",
            "uri": rtsp_url,
            "reconnect_delay_ms": 500,
        }
        camera["fps"] = 5
        camera["width"] = 640
        camera["height"] = 480
        cameras.append(camera)
    camera_config["cameras"] = cameras
    camera_path.write_text(
        json.dumps(camera_config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    backend_path = config_dir / "backend_config.json"
    backend = json.loads(backend_path.read_text(encoding="utf-8"))
    occupied = {
        "class_name": "product",
        "confidence": 0.95,
        "bbox": [0.15, 0.35, 0.4, 0.75],
    }
    empty = {
        "class_name": "empty_slot",
        "confidence": 0.95,
        "bbox": [0.15, 0.35, 0.4, 0.75],
    }
    backend["backend_type"] = "mock"
    backend["model_version"] = "synthetic-multi-rtsp-fixture"
    backend["options"] = {
        "synthetic_cycle": [
            {"duration_ms": 4000, "detections": [occupied]},
            {"duration_ms": 8000, "detections": [empty]},
        ]
    }
    backend_path.write_text(
        json.dumps(backend, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    alarm_path = config_dir / "alarm_config.json"
    alarm = json.loads(alarm_path.read_text(encoding="utf-8"))
    alarm["defaults"]["confirm_ms"] = 1000
    alarm["defaults"]["recover_ms"] = 1000
    alarm["defaults"]["alarm_cooldown_ms"] = 1000
    alarm["overrides"] = {}
    alarm_path.write_text(json.dumps(alarm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    mqtt_path = config_dir / "mqtt_config.json"
    mqtt = json.loads(mqtt_path.read_text(encoding="utf-8"))
    mqtt.update(
        {
            "enabled": True,
            "host": "127.0.0.1",
            "port": mqtt_port,
            "client_id": f"shelf-multi-rtsp-{os.getpid()}",
            "topic_prefix": "shelf/multi-e2e",
            "publish_timeout_ms": 3000,
            "outbox_ttl_ms": 600000,
            "outbox_retention_ms": 604800000,
            "tls_enabled": False,
        }
    )
    mqtt_path.write_text(json.dumps(mqtt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config_dir, data_dir, weights_dir


def _start_app(
    docker: str,
    image: str,
    name: str,
    config_dir: Path,
    weights_dir: Path,
    data_dir: Path,
    token: str,
    log_path: Path,
) -> tuple[subprocess.Popen[str], IO[str]]:
    handle = log_path.open("a", encoding="utf-8")
    process = subprocess.Popen(
        [
            docker,
            "run",
            "--rm",
            "--no-healthcheck",
            "--name",
            name,
            "--network",
            "host",
            "--read-only",
            "--tmpfs",
            "/tmp:size=64m,mode=1777",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            f"SHELF_API_TOKEN={token}",
            "-e",
            "OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp|stimeout;5000000",
            "-v",
            f"{config_dir}:/app/config:ro",
            "-v",
            f"{weights_dir}:/app/weights:ro",
            "-v",
            f"{data_dir}:/app/data",
            image,
            "shelf-inspect",
            "serve",
            "--config",
            "/app/config",
        ],
        stdout=handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return process, handle


def _stop_app(
    docker: str,
    name: str,
    process: subprocess.Popen[str],
    handle: IO[str],
) -> int:
    if process.poll() is None:
        try:
            _run([docker, "stop", "-t", "10", name], timeout=30)
        except Exception:
            pass
    code = process.wait(timeout=20)
    handle.close()
    return code


def _screenshot_stats(data_dir: Path) -> tuple[int, int]:
    files = list((data_dir / "screenshots").rglob("*.jpg")) if data_dir.exists() else []
    return len(files), sum(path.stat().st_size for path in files if path.is_file())


def _copy_database(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(source, timeout=10)
    target_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(target_connection)
    finally:
        target_connection.close()
        source_connection.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run multi-camera RTSP, MQTT outage/backfill and disk quota fault soak."
    )
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--image", default="rt-fde-shelf-inspect:multi-rtsp-e2e")
    parser.add_argument("--cameras", type=int, choices=(2, 4), default=4)
    parser.add_argument("--duration-sec", type=float, default=300.0)
    parser.add_argument("--sample-sec", type=float, default=15.0)
    parser.add_argument("--screenshot-quota-bytes", type=int, default=100 * 1024)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--skip-build", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.duration_sec < 90:
        raise SoakError("duration must be at least 90 seconds")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = (
        Path(args.output_dir) if args.output_dir else ROOT / "logs" / f"multi-rtsp-{stamp}"
    ).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    token = f"multi-rtsp-{os.urandom(16).hex()}"
    broker_name = f"shelf-multi-broker-{os.getpid()}"
    app_name = f"shelf-multi-app-{os.getpid()}"
    api_port = _free_port()
    mqtt_port = _free_port()
    used_ports: set[int] = {api_port, mqtt_port}
    rtsp_ports: list[int] = []
    while len(rtsp_ports) < args.cameras:
        port = _free_port()
        if port not in used_ports:
            used_ports.add(port)
            rtsp_ports.append(port)
    api_url = f"http://127.0.0.1:{api_port}"
    rtsp_procs: list[subprocess.Popen[str]] = []
    app_proc: subprocess.Popen[str] | None = None
    app_log: IO[str] | None = None
    broker_started = False
    app_paused = False
    subscriber: subprocess.Popen[str] | None = None
    subscriber_log: IO[str] | None = None

    try:
        _run([args.docker, "version"], timeout=30)
        if not args.skip_build:
            _run(
                [
                    args.docker,
                    "build",
                    "-f",
                    str(ROOT / "docker" / "Dockerfile"),
                    "-t",
                    args.image,
                    str(ROOT),
                ],
                timeout=600,
            )

        with tempfile.TemporaryDirectory(prefix="shelf-multi-rtsp-") as temp:
            work = Path(temp)
            rtsp_urls: list[str] = []
            for index, port in enumerate(rtsp_ports, start=1):
                process, url = _start_rtsp_server(
                    port,
                    output_dir / f"rtsp-camera-{index:02d}.log",
                )
                rtsp_procs.append(process)
                rtsp_urls.append(url)
            config_dir, data_dir, weights_dir = _write_multi_config(
                work,
                rtsp_urls=rtsp_urls,
                api_port=api_port,
                mqtt_port=mqtt_port,
                screenshot_quota_bytes=args.screenshot_quota_bytes,
            )
            _start_broker(args.docker, broker_name, mqtt_port)
            broker_started = True
            expected_cameras = {f"cam-{index:02d}" for index in range(1, args.cameras + 1)}
            initial_messages_path = output_dir / "mqtt-initial.ndjson"
            subscriber, subscriber_log = _start_subscriber(
                args.docker,
                broker_name,
                "shelf/multi-e2e/#",
                None,
                initial_messages_path,
            )
            app_proc, app_log = _start_app(
                args.docker,
                args.image,
                app_name,
                config_dir,
                weights_dir,
                data_dir,
                token,
                output_dir / "service.log",
            )
            started = time.monotonic()
            _, baseline = _wait_http(
                f"{api_url}/readyz",
                token,
                lambda _status, body: bool(body and body.get("ready")),
                30,
                app_proc,
            )
            _wait_mqtt_cameras(initial_messages_path, expected_cameras, 120)
            if subscriber.poll() is None:
                subscriber.terminate()
                try:
                    subscriber.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    subscriber.kill()
            if subscriber_log is not None:
                subscriber_log.close()
            subscriber = None
            subscriber_log = None
            initial_messages = _mqtt_messages(initial_messages_path)
            db_path = data_dir / "shelf.sqlite3"
            _wait_db_value(
                db_path,
                "SELECT COUNT(*) FROM outbox WHERE sent_at_ms IS NOT NULL",
                lambda value: int(value or 0) >= args.cameras,
                30,
            )

            _run([args.docker, "stop", "-t", "5", broker_name], timeout=30)
            offline_started = time.monotonic()
            pending_count = int(
                _wait_db_value(
                    db_path,
                    "SELECT COUNT(*) FROM outbox WHERE sent_at_ms IS NULL AND expired_at_ms IS NULL",
                    lambda value: int(value or 0) >= args.cameras,
                    60,
                )
                or 0
            )
            offline_accumulate_ms = round((time.monotonic() - offline_started) * 1000)
            with sqlite3.connect(db_path, timeout=10) as connection:
                pending_ids = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT event_id FROM outbox WHERE sent_at_ms IS NULL "
                        "AND expired_at_ms IS NULL ORDER BY created_at_ms"
                    ).fetchall()
                ]
            pending_count = len(pending_ids)
            if pending_count <= 0:
                raise SoakError("no MQTT events accumulated while broker was offline")

            _run([args.docker, "pause", app_name], timeout=30)
            app_paused = True
            _run([args.docker, "start", broker_name], timeout=30)
            _wait_port("127.0.0.1", mqtt_port, 20)
            backfill_messages_path = output_dir / "mqtt-backfill.ndjson"
            subscriber, subscriber_log = _start_subscriber(
                args.docker,
                broker_name,
                "shelf/multi-e2e/#",
                pending_count,
                backfill_messages_path,
            )
            _run([args.docker, "unpause", app_name], timeout=30)
            app_paused = False
            _wait_file_lines(backfill_messages_path, pending_count, 120)
            subscriber.wait(timeout=30)
            if subscriber_log is not None:
                subscriber_log.close()
            subscriber = None
            subscriber_log = None
            placeholders = ",".join("?" for _ in pending_ids)
            _wait_db_value(
                db_path,
                f"SELECT COUNT(*) FROM outbox WHERE event_id IN ({placeholders}) "
                "AND sent_at_ms IS NOT NULL",
                lambda value: int(value or 0) == pending_count,
                60,
                tuple(pending_ids),
            )
            backfill_messages = _mqtt_messages(backfill_messages_path)

            pre_restart_incidents = int(
                _db_query(db_path, "SELECT COUNT(*) FROM incidents")[0]
            )
            pre_restart_images = int(_db_query(db_path, "SELECT COUNT(*) FROM images")[0])
            restart_started = time.monotonic()
            assert app_proc is not None and app_log is not None
            _stop_app(args.docker, app_name, app_proc, app_log)
            app_proc, app_log = _start_app(
                args.docker,
                args.image,
                app_name,
                config_dir,
                weights_dir,
                data_dir,
                token,
                output_dir / "service.log",
            )
            _, restarted = _wait_http(
                f"{api_url}/readyz",
                token,
                lambda _status, body: bool(body and body.get("ready")),
                30,
                app_proc,
            )
            restart_ready_ms = round((time.monotonic() - restart_started) * 1000)
            post_restart_incidents = int(
                _db_query(db_path, "SELECT COUNT(*) FROM incidents")[0]
            )
            post_restart_images = int(_db_query(db_path, "SELECT COUNT(*) FROM images")[0])
            if post_restart_incidents < pre_restart_incidents:
                raise SoakError("incident data disappeared after process restart")
            if post_restart_images < pre_restart_images:
                raise SoakError("image index disappeared after process restart")

            samples: list[dict[str, Any]] = []
            max_rss_kb = 0
            max_queue_depth = 0
            ready_count = 0
            end_at = started + args.duration_sec
            while time.monotonic() < end_at:
                if app_proc.poll() is not None:
                    raise SoakError(f"service exited during soak: {app_proc.returncode}")
                status, body = _http_json(f"{api_url}/readyz", token, allow_error=True)
                rss_kb = _container_rss_kb(args.docker, app_name)
                max_rss_kb = max(max_rss_kb, rss_kb)
                resources = (body or {}).get("resources") or {}
                queue_depth = int(resources.get("queue_depth", 0) or 0)
                max_queue_depth = max(max_queue_depth, queue_depth)
                ready = status == 200 and bool((body or {}).get("ready"))
                ready_count += int(ready)
                samples.append(
                    {
                        "sampled_at_ms": int(time.time() * 1000),
                        "http_status": status,
                        "ready": ready,
                        "frames": int((body or {}).get("frames", 0) or 0),
                        "events": int((body or {}).get("events", 0) or 0),
                        "queue_depth": queue_depth,
                        "rss_kb": rss_kb,
                        "cameras": (body or {}).get("cameras") or {},
                    }
                )
                remaining = end_at - time.monotonic()
                if remaining > 0:
                    time.sleep(min(args.sample_sec, remaining))

            _, final_status = _http_json(f"{api_url}/readyz", token, allow_error=True)
            app_exit_code = _stop_app(args.docker, app_name, app_proc, app_log)
            app_proc = None
            app_log = None

            incident_count = int(_db_query(db_path, "SELECT COUNT(*) FROM incidents")[0])
            event_count = int(_db_query(db_path, "SELECT COUNT(*) FROM alarm_events")[0])
            db_image_count = int(_db_query(db_path, "SELECT COUNT(*) FROM images")[0])
            file_image_count, screenshot_bytes = _screenshot_stats(data_dir)
            if screenshot_bytes > args.screenshot_quota_bytes:
                raise SoakError(
                    f"screenshot quota exceeded: {screenshot_bytes} > "
                    f"{args.screenshot_quota_bytes}"
                )
            if db_image_count != file_image_count:
                raise SoakError(
                    f"image index/file mismatch: {db_image_count} != {file_image_count}"
                )
            if event_count <= file_image_count:
                raise SoakError("screenshot quota pruning was not exercised")

            first_sample = samples[0] if samples else {}
            last_sample = samples[-1] if samples else {}
            sample_elapsed_ms = int(last_sample.get("sampled_at_ms", 0)) - int(
                first_sample.get("sampled_at_ms", 0)
            )
            frame_delta = int(last_sample.get("frames", 0)) - int(
                first_sample.get("frames", 0)
            )
            aggregate_fps = round(frame_delta / (sample_elapsed_ms / 1000), 3) if sample_elapsed_ms else 0
            per_camera_fps: dict[str, float] = {}
            for camera_id in sorted(expected_cameras):
                first_camera = ((first_sample.get("cameras") or {}).get(camera_id) or {})
                last_camera = ((last_sample.get("cameras") or {}).get(camera_id) or {})
                delta = int(last_camera.get("frames_inferred", 0)) - int(
                    first_camera.get("frames_inferred", 0)
                )
                per_camera_fps[camera_id] = (
                    round(delta / (sample_elapsed_ms / 1000), 3) if sample_elapsed_ms else 0
                )

            _copy_database(db_path, output_dir / "shelf.sqlite3")
            _write_json(output_dir / "samples.json", samples)
            report = {
                "status": "passed",
                "started_at": stamp,
                "cameras": args.cameras,
                "duration_sec": args.duration_sec,
                "samples": len(samples),
                "ready_samples": ready_count,
                "ready_ratio": round(ready_count / max(len(samples), 1), 4),
                "aggregate_fps": aggregate_fps,
                "per_camera_fps": per_camera_fps,
                "max_rss_kb": max_rss_kb,
                "max_queue_depth": max_queue_depth,
                "initial_mqtt_messages": len(initial_messages),
                "offline_pending_events": pending_count,
                "offline_accumulate_ms": offline_accumulate_ms,
                "backfill_messages": len(backfill_messages),
                "backfill_cameras": sorted(
                    {str(item.get("camera_id")) for item in backfill_messages}
                ),
                "process_restart_ready_ms": restart_ready_ms,
                "pre_restart_incidents": pre_restart_incidents,
                "post_restart_incidents": post_restart_incidents,
                "incidents": incident_count,
                "alarm_events": event_count,
                "screenshot_quota_bytes": args.screenshot_quota_bytes,
                "screenshot_bytes": screenshot_bytes,
                "screenshot_files": file_image_count,
                "service_exit_code": app_exit_code,
                "final_frames": int((final_status or {}).get("frames", 0) or 0),
                "final_store": (final_status or {}).get("store"),
                "scope_note": (
                    "Synthetic VP8 RTSP streams and mock detections validate concurrency and "
                    "failure handling only; they are not model accuracy or target hardware results."
                ),
            }
            _write_json(output_dir / "summary.json", report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
    finally:
        if subscriber is not None and subscriber.poll() is None:
            subscriber.terminate()
            try:
                subscriber.wait(timeout=5)
            except subprocess.TimeoutExpired:
                subscriber.kill()
        if subscriber_log is not None:
            subscriber_log.close()
        if app_paused:
            try:
                _run([args.docker, "unpause", app_name], timeout=30)
            except Exception:
                pass
        if app_proc is not None and app_proc.poll() is None:
            try:
                _run([args.docker, "stop", "-t", "10", app_name], timeout=30)
            except Exception:
                pass
            try:
                app_proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                app_proc.kill()
        if app_log is not None:
            app_log.close()
        for process in rtsp_procs:
            _stop_process(process)
        if broker_started:
            try:
                _run([args.docker, "rm", "-f", broker_name], timeout=30)
            except Exception:
                pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (SoakError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
