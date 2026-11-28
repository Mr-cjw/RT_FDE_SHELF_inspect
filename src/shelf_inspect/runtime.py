from __future__ import annotations

import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from typing import Any

from shelf_inspect.api.server import ApiServer
from shelf_inspect.capture.sources import create_source
from shelf_inspect.capture.worker import CameraWorker
from shelf_inspect.common.resources import probe_resources
from shelf_inspect.config import ConfigBundle, load_config_bundle
from shelf_inspect.config_reload import hot_reload_error
from shelf_inspect.detector.pipeline import InspectionPipeline
from shelf_inspect.infer_backend.factory import get_engine
from shelf_inspect.mqtt_client.sender import OutboxWorker, PahoMqttSender
from shelf_inspect.scheduler.frames import LatestFrameQueue, RoundRobinFrameSelector
from shelf_inspect.status import ServiceStatus
from shelf_inspect.storage.sqlite_store import SqliteStore

logger = logging.getLogger(__name__)


def run_service(
    bundle: ConfigBundle,
    duration_sec: float | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    stop = stop_event or threading.Event()
    previous_handlers: dict[int, Callable[[int, Any], Any]] = {}

    def request_stop(*_: object) -> None:
        stop.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.getsignal(signum)
        signal.signal(signum, request_stop)

    active_bundle = bundle
    active_bundle.app.data_dir.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(active_bundle.app.data_dir / "shelf.sqlite3")
    status = ServiceStatus(active_bundle.app.runtime.heartbeat_timeout_ms)
    engine = get_engine(active_bundle.backend)
    api: ApiServer | None = None
    mqtt_sender: PahoMqttSender | None = None
    outbox_thread: threading.Thread | None = None
    outbox_stop = threading.Event()
    workers: list[CameraWorker] = []
    queues: list[tuple[str, LatestFrameQueue]] = []

    def status_provider() -> dict[str, Any]:
        body = status.snapshot()
        body.update(
            {
                "site_id": active_bundle.app.site_id,
                "config_hash": active_bundle.config_hash,
                "profile": active_bundle.profile,
                "backend": active_bundle.backend.backend_type,
                "model_version": active_bundle.backend.model_version,
                "store": store.health(),
            }
        )
        return body

    try:
        engine.load_model()
        status.mark_ready()
        status.mark_config_reload(active_bundle.config_hash)
        pipeline = InspectionPipeline(active_bundle, store)
        if active_bundle.app.screenshot.enabled:
            try:
                store.prune_images(
                    image_root=active_bundle.app.data_dir / "screenshots",
                    now_ms=int(time.time() * 1000),
                    max_age_ms=active_bundle.app.screenshot.max_age_ms,
                    max_bytes=active_bundle.app.screenshot.max_bytes,
                )
            except Exception:
                logger.exception("startup screenshot pruning failed")

        for camera in active_bundle.cameras:
            if not camera.enabled:
                continue
            source = create_source(camera)
            frame_queue = LatestFrameQueue(active_bundle.scheduler.camera_queue_size)
            worker = CameraWorker(
                camera=camera,
                source=source,
                queue=frame_queue,
                stop_event=stop,
                on_health=status.update_camera,
            )
            workers.append(worker)
            queues.append((camera.id, frame_queue))
            status.update_camera(camera.id, source.health())
            worker.start()

        token = os.environ.get(active_bundle.app.api.token_env) or None
        api = ApiServer(
            store=store,
            host=active_bundle.app.api.host,
            port=active_bundle.app.api.port,
            token=token,
            status_provider=status_provider,
        )
        api.start()

        outbox_worker: OutboxWorker | None = None
        if active_bundle.mqtt.enabled:
            # Do not couple detection startup to broker availability. The
            # sender reconnects lazily and failed publishes stay in outbox.
            mqtt_sender = PahoMqttSender(active_bundle.mqtt)
            outbox_worker = OutboxWorker(
                store,
                mqtt_sender,
                site_id=active_bundle.app.site_id,
                summary_topic=active_bundle.mqtt.summary_topic,
                ttl_ms=active_bundle.mqtt.outbox_ttl_ms,
                retention_ms=active_bundle.mqtt.outbox_retention_ms,
            )

            def outbox_loop() -> None:
                while not outbox_stop.wait(active_bundle.app.runtime.outbox_interval_ms / 1000):
                    try:
                        outbox_worker.process_once(int(time.time() * 1000))
                    except Exception:
                        logger.exception("outbox processing failed")

            outbox_thread = threading.Thread(
                target=outbox_loop,
                name="shelf-outbox",
                daemon=True,
            )
            outbox_thread.start()

        deadline = time.monotonic() + duration_sec if duration_sec is not None else None
        next_resource_probe = 0.0
        next_config_check = time.monotonic() + active_bundle.app.runtime.config_reload_interval_ms / 1000
        rejected_reload_key: tuple[str, str] | None = None
        selector = RoundRobinFrameSelector(queues)
        while not stop.is_set():
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                break
            if now >= next_config_check:
                try:
                    candidate = load_config_bundle(
                        active_bundle.config_dir,
                        profile=active_bundle.profile,
                    )
                except Exception as exc:
                    error = f"config reload validation failed: {exc}"
                    if rejected_reload_key != ("parse", str(exc)):
                        status.mark_config_reload(active_bundle.config_hash, error)
                        logger.warning(error)
                    rejected_reload_key = ("parse", str(exc))
                else:
                    if candidate.config_hash != active_bundle.config_hash:
                        error = hot_reload_error(active_bundle, candidate)
                        if error:
                            if rejected_reload_key != (candidate.config_hash, error):
                                status.mark_config_reload(active_bundle.config_hash, error)
                                logger.warning("config reload rejected: %s", error)
                            rejected_reload_key = (candidate.config_hash, error)
                        else:
                            pipeline.reconfigure(candidate)
                            active_bundle = candidate
                            status.mark_config_reload(active_bundle.config_hash)
                            rejected_reload_key = None
                            logger.info(
                                "config hot reloaded: hash=%s", active_bundle.config_hash
                            )
                    else:
                        rejected_reload_key = None
                next_config_check = now + active_bundle.app.runtime.config_reload_interval_ms / 1000
            if now >= next_resource_probe:
                queue_depth = sum(queue.metrics().depth for _, queue in queues)
                queue_limit = sum(queue.maxsize for _, queue in queues)
                snapshot = probe_resources(active_bundle.app.data_dir, queue_size=queue_depth)
                status.update_resources(
                    {
                        "npu_util": snapshot.npu_util,
                        "memory_util": round(snapshot.memory_util, 6),
                        "disk_util": round(snapshot.disk_util, 6),
                        "queue_depth": queue_depth,
                        "queue_limit": queue_limit,
                        "probed_at_ms": int(time.time() * 1000),
                    }
                )
                next_resource_probe = (
                    now + active_bundle.scheduler.resource_probe_interval_ms / 1000
                )

            frame = selector.next_frame()
            if frame is None:
                stop.wait(0.01)
                continue

            try:
                detections = engine.infer(frame)
                events = pipeline.process_frame(frame, detections)
                status.mark_ready()
                status.mark_frame(frame.camera_id)
                if events:
                    status.mark_events(len(events))
            except Exception as exc:
                status.mark_backend_error(str(exc))
                logger.exception("inference/pipeline failed: %s", frame.camera_id)
        return 0
    finally:
        stop.set()
        outbox_stop.set()
        if outbox_thread is not None:
            outbox_thread.join(timeout=5)
        if mqtt_sender is not None:
            mqtt_sender.close()
        if api is not None:
            api.stop()
        for worker in workers:
            worker.join(timeout=5)
            if worker.is_alive():
                worker.source.close()
        engine.release()
        store.close()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
