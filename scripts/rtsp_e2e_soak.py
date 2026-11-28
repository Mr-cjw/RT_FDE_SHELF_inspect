#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

ROOT = Path(__file__).resolve().parents[1]
RTSP_SERVER = ROOT / "scripts" / "rtsp_test_server.py"


class SoakError(RuntimeError):
    pass


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _run(command: list[str], *, timeout: float = 180.0) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise SoakError(
            f"command failed ({completed.returncode}): {' '.join(command)}: {detail[:1500]}"
        )
    return completed


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _http_json(
    url: str,
    token: str | None = None,
    *,
    allow_error: bool = False,
) -> tuple[int, dict[str, Any] | None]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if not allow_error:
            raise
        try:
            body = json.loads(exc.read())
        except Exception:
            body = None
        return exc.code, body


def _wait_http(
    url: str,
    token: str,
    predicate: Callable[[int, dict[str, Any] | None], bool],
    timeout_sec: float,
    process: subprocess.Popen[str] | None = None,
) -> tuple[int, dict[str, Any] | None]:
    deadline = time.monotonic() + timeout_sec
    last_status: int | None = None
    last_error = ""
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise SoakError(f"service exited early with code {process.returncode}")
        try:
            status, body = _http_json(url, token, allow_error=True)
            last_status = status
            if predicate(status, body):
                return status, body
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise SoakError(f"HTTP condition timed out: status={last_status}, error={last_error}")


def _readline_timeout(stream: IO[str] | None, timeout_sec: float) -> str:
    if stream is None:
        return ""
    ready, _, _ = select.select([stream], [], [], timeout_sec)
    if not ready:
        return ""
    return stream.readline().strip()


def _stop_process(process: subprocess.Popen[str] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _write_config(
    work: Path,
    *,
    rtsp_url: str,
    api_port: int,
    mqtt_port: int,
) -> tuple[Path, Path, Path]:
    config_dir = work / "config"
    data_dir = work / "data"
    shutil.copytree(ROOT / "config", config_dir)
    data_dir.mkdir()

    app_path = config_dir / "app_config.json"
    app = json.loads(app_path.read_text(encoding="utf-8"))
    app["data_dir"] = "/app/data"
    app["api"]["host"] = "127.0.0.1"
    app["api"]["port"] = api_port
    app["api"]["token_env"] = "SHELF_API_TOKEN"
    app["runtime"]["heartbeat_timeout_ms"] = 3000
    app["runtime"]["outbox_interval_ms"] = 1000
    app["runtime"]["config_reload_interval_ms"] = 60000
    app_path.write_text(json.dumps(app, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    camera_path = config_dir / "camera_config.json"
    camera = json.loads(camera_path.read_text(encoding="utf-8"))
    camera["cameras"][0]["source"] = {
        "type": "rtsp",
        "uri": rtsp_url,
        "reconnect_delay_ms": 500,
    }
    camera["cameras"][0]["fps"] = 5
    camera["cameras"][0]["width"] = 640
    camera["cameras"][0]["height"] = 480
    camera_path.write_text(
        json.dumps(camera, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    backend_path = config_dir / "backend_config.json"
    backend = json.loads(backend_path.read_text(encoding="utf-8"))
    backend["backend_type"] = "mock"
    backend["model_version"] = "synthetic-rtsp-fixture"
    backend["options"] = {
        "synthetic_detections": [
            {
                "class_name": "empty_slot",
                "confidence": 0.95,
                "bbox": [0.15, 0.35, 0.4, 0.75],
            }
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
    alarm["overrides"] = {}
    alarm_path.write_text(
        json.dumps(alarm, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    mqtt_path = config_dir / "mqtt_config.json"
    mqtt = json.loads(mqtt_path.read_text(encoding="utf-8"))
    mqtt.update(
        {
            "enabled": True,
            "host": "127.0.0.1",
            "port": mqtt_port,
            "topic_prefix": "shelf/rtsp-e2e",
            "publish_timeout_ms": 3000,
            "outbox_ttl_ms": 600000,
            "outbox_retention_ms": 604800000,
            "tls_enabled": False,
        }
    )
    mqtt_path.write_text(
        json.dumps(mqtt, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    weights_dir = work / "weights"
    shutil.copytree(ROOT / "weights", weights_dir)
    return config_dir, data_dir, weights_dir


def _start_rtsp_server(
    port: int,
    log_path: Path,
    *,
    wait_sec: float = 15.0,
) -> tuple[subprocess.Popen[str], str]:
    stderr_handle = log_path.open("a", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            str(RTSP_SERVER),
            "--port",
            str(port),
            "--path",
            "/shelf",
            "--width",
            "640",
            "--height",
            "480",
            "--fps",
            "5",
        ],
        stdout=subprocess.PIPE,
        stderr=stderr_handle,
        text=True,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
    )
    line = _readline_timeout(process.stdout, wait_sec)
    if not line:
        _stop_process(process)
        detail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
        raise SoakError(f"RTSP test server did not become ready: {detail}")
    try:
        info = json.loads(line)
    except json.JSONDecodeError as exc:
        _stop_process(process)
        raise SoakError(f"invalid RTSP server readiness output: {line}") from exc
    if info.get("status") != "ready":
        _stop_process(process)
        raise SoakError(f"RTSP test server failed to start: {line}")
    return process, str(info["url"])


def _start_broker(docker: str, name: str, port: int) -> None:
    _run(
        [
            docker,
            "run",
            "-d",
            "--name",
            name,
            "-p",
            f"127.0.0.1:{port}:1883",
            "-v",
            f"{ROOT / 'docker' / 'mosquitto-test.conf'}:/mosquitto/config/mosquitto.conf:ro",
            "eclipse-mosquitto:2",
        ],
        timeout=120,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise SoakError("Mosquitto test broker did not start")


def _container_rss_kb(docker: str, name: str) -> int:
    try:
        usage = _run(
            [docker, "stats", "--no-stream", "--format", "{{.MemUsage}}", name],
            timeout=20,
        ).stdout.strip()
        current = usage.split("/", 1)[0].strip()
        match = re.fullmatch(r"([0-9.]+)\s*([KMG]i?B|B)", current)
        if match is None:
            return 0
        value = float(match.group(1))
        unit = match.group(2)
        multipliers = {"B": 1 / 1024, "KiB": 1, "MiB": 1024, "GiB": 1024 * 1024}
        return int(value * multipliers[unit])
    except Exception:
        return 0


def _find_screenshot(
    api_body: dict[str, Any],
    data_dir: Path,
) -> tuple[dict[str, Any], Path] | None:
    for item in api_body.get("items", []):
        payload = item.get("payload") or {}
        screenshot = (payload.get("evidence") or {}).get("screenshot") or {}
        raw_path = str(screenshot.get("path") or "")
        if not raw_path:
            continue
        container_root = Path("/app/data")
        try:
            relative = Path(raw_path).relative_to(container_root)
        except ValueError:
            continue
        host_path = data_dir / relative
        if host_path.is_file() and host_path.stat().st_size > 0:
            return item, host_path
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run RTSP -> OpenCV -> state machine -> screenshot/MQTT/API software soak."
    )
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--image", default="rt-fde-shelf-inspect:rtsp-e2e")
    parser.add_argument("--duration-sec", type=float, default=1800.0)
    parser.add_argument("--sample-sec", type=float, default=15.0)
    parser.add_argument("--outage-after-sec", type=float, default=20.0)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--skip-build", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.duration_sec < args.outage_after_sec + 30:
        raise SoakError("duration must exceed outage time by at least 30 seconds")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = (
        Path(args.output_dir)
        if args.output_dir
        else ROOT / "logs" / f"rtsp-e2e-{stamp}"
    ).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    token = f"rtsp-e2e-{os.urandom(16).hex()}"
    broker_name = f"shelf-rtsp-broker-{os.getpid()}"
    app_name = f"shelf-rtsp-app-{os.getpid()}"
    api_port = _free_port()
    rtsp_port = _free_port()
    mqtt_port = _free_port()
    while len({api_port, rtsp_port, mqtt_port}) != 3:
        api_port = _free_port()
        rtsp_port = _free_port()
        mqtt_port = _free_port()
    api_url = f"http://127.0.0.1:{api_port}"
    broker_started = False
    app_proc: subprocess.Popen[str] | None = None
    rtsp_proc: subprocess.Popen[str] | None = None
    subscriber: subprocess.Popen[str] | None = None
    app_log_handle: IO[str] | None = None
    mqtt_message_path = output_dir / "mqtt-message.json"
    subscriber_log_handle: IO[str] | None = None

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

        with tempfile.TemporaryDirectory(prefix="shelf-rtsp-e2e-") as temp:
            work = Path(temp)
            probe_port = rtsp_port
            rtsp_proc, rtsp_url = _start_rtsp_server(
                probe_port,
                output_dir / "rtsp-server.log",
            )
            config_dir, data_dir, weights_dir = _write_config(
                work,
                rtsp_url=rtsp_url,
                api_port=api_port,
                mqtt_port=mqtt_port,
            )
            _start_broker(args.docker, broker_name, mqtt_port)
            broker_started = True
            subscriber_log_handle = mqtt_message_path.open("w", encoding="utf-8")
            subscriber = subprocess.Popen(
                [
                    args.docker,
                    "exec",
                    broker_name,
                    "mosquitto_sub",
                    "-h",
                    "127.0.0.1",
                    "-t",
                    "shelf/rtsp-e2e/#",
                    "-C",
                    "1",
                    "-W",
                    "120",
                ],
                stdout=subscriber_log_handle,
                stderr=subprocess.STDOUT,
                text=True,
            )

            app_log_handle = (output_dir / "service.log").open("w", encoding="utf-8")
            app_proc = subprocess.Popen(
                [
                    args.docker,
                    "run",
                    "--rm",
                    "--no-healthcheck",
                    "--name",
                    app_name,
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
                    args.image,
                    "shelf-inspect",
                    "serve",
                    "--config",
                    "/app/config",
                    "--duration-sec",
                    str(args.duration_sec),
                ],
                stdout=app_log_handle,
                stderr=subprocess.STDOUT,
                text=True,
            )
            started = time.monotonic()
            _wait_http(
                f"{api_url}/readyz",
                token,
                lambda _status, body: bool(body and body.get("ready")),
                30,
                app_proc,
            )

            incident: dict[str, Any] | None = None
            screenshot_path: Path | None = None
            incident_deadline = time.monotonic() + 30
            while time.monotonic() < incident_deadline:
                _, incidents = _http_json(
                    f"{api_url}/api/v1/incidents?limit=20",
                    token,
                    allow_error=True,
                )
                found = _find_screenshot(incidents or {}, data_dir)
                if found is not None:
                    incident, screenshot_path = found
                    break
                if app_proc.poll() is not None:
                    raise SoakError(f"service exited before first incident: {app_proc.returncode}")
                time.sleep(0.5)
            if incident is None or screenshot_path is None:
                raise SoakError("no alarm incident with screenshot was produced")
            if screenshot_path.read_bytes()[:2] != b"\xff\xd8":
                raise SoakError("alarm screenshot is not a JPEG file")

            wait_until = started + args.outage_after_sec
            while time.monotonic() < wait_until:
                time.sleep(min(0.5, wait_until - time.monotonic()))
            outage_started = time.monotonic()
            _stop_process(rtsp_proc)
            rtsp_proc = None
            _wait_http(
                f"{api_url}/readyz",
                token,
                lambda status, body: status != 200 or not bool((body or {}).get("ready")),
                20,
                app_proc,
            )
            outage_detected_ms = round((time.monotonic() - outage_started) * 1000)
            rtsp_proc, _ = _start_rtsp_server(
                rtsp_port,
                output_dir / "rtsp-server-restart.log",
            )
            _, recovered = _wait_http(
                f"{api_url}/readyz",
                token,
                lambda _status, body: bool(body and body.get("ready")),
                30,
                app_proc,
            )
            recovery_ms = round((time.monotonic() - outage_started) * 1000)
            camera_health = ((recovered or {}).get("cameras") or {}).get("cam-01", {})
            if int(camera_health.get("reconnects", 0)) < 1:
                raise SoakError("camera health did not record an RTSP reconnect")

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
            app_exit_code = app_proc.wait(timeout=30)
            if app_exit_code != 0:
                raise SoakError(f"service soak exited with code {app_exit_code}")
            if subscriber is not None:
                subscriber.wait(timeout=40)
            mqtt_payload = json.loads(mqtt_message_path.read_text(encoding="utf-8"))
            if mqtt_payload.get("event_type") != "incident_opened":
                raise SoakError("MQTT subscriber did not receive the alarm event")
            mqtt_payload["_received_message"] = True
            shutil.copy2(screenshot_path, output_dir / "screenshot.jpg")
            database_path = data_dir / "shelf.sqlite3"
            if database_path.is_file():
                shutil.copy2(database_path, output_dir / "shelf.sqlite3")

            final_status = json.loads(json.dumps(recovered or {}))
            report = {
                "status": "passed",
                "started_at": stamp,
                "duration_sec": args.duration_sec,
                "sample_sec": args.sample_sec,
                "samples": len(samples),
                "ready_samples": ready_count,
                "ready_ratio": round(ready_count / max(len(samples), 1), 4),
                "max_rss_kb": max_rss_kb,
                "max_queue_depth": max_queue_depth,
                "rtsp_url": rtsp_url,
                "outage_detected_ms": outage_detected_ms,
                "recovery_ms": recovery_ms,
                "camera_reconnects": int(camera_health.get("reconnects", 0)),
                "incident_id": incident.get("id"),
                "screenshot_bytes": screenshot_path.stat().st_size,
                "mqtt_event_type": mqtt_payload.get("event_type"),
                "final_frames": int((samples[-1] if samples else {}).get("frames", 0)),
                "final_events": int((samples[-1] if samples else {}).get("events", 0)),
                "service_exit_code": app_exit_code,
                "config_reload": final_status.get("config_reload"),
                "store": final_status.get("store"),
                "scope_note": (
                    "Synthetic RTSP/VP8 and mock detections validate software plumbing only; "
                    "this is not YOLO accuracy, camera quality or hardware performance evidence."
                ),
            }
            _write_json(output_dir / "samples.json", samples)
            _write_json(output_dir / "mqtt-message.json", mqtt_payload)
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
        if subscriber_log_handle is not None:
            subscriber_log_handle.close()
        _stop_process(rtsp_proc)
        if app_proc is not None and app_proc.poll() is None:
            try:
                _run([args.docker, "stop", "-t", "10", app_name], timeout=30)
            except Exception:
                pass
            try:
                app_proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                app_proc.kill()
        if app_log_handle is not None:
            app_log_handle.close()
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
