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
from shelf_inspect.config import ConfigBundle
from shelf_inspect.detector.pipeline import InspectionPipeline
from shelf_inspect.infer_backend.factory import get_engine
from shelf_inspect.mqtt_client.sender import OutboxWorker, PahoMqttSender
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

    bundle.app.data_dir.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(bundle.app.data_dir / "shelf.sqlite3")
    status = ServiceStatus(bundle.app.runtime.heartbeat_timeout_ms)
    engine = get_engine(bundle.backend)
    api: ApiServer | None = None
    mqtt_sender: PahoMqttSender | None = None
    outbox_thread: threading.Thread | None = None
    outbox_stop = threading.Event()
    sources = []

    def status_provider() -> dict[str, Any]:
        body = status.snapshot()
        body.update(
            {
                "site_id": bundle.app.site_id,
                "config_hash": bundle.config_hash,
                "profile": bundle.profile,
                "backend": bundle.backend.backend_type,
                "model_version": bundle.backend.model_version,
                "store": store.health(),
            }
        )
        return body

    try:
        engine.load_model()
        status.mark_ready()
        pipeline = InspectionPipeline(bundle, store)
        if bundle.app.screenshot.enabled:
            try:
                store.prune_images(
                    image_root=bundle.app.data_dir / "screenshots",
                    now_ms=int(time.time() * 1000),
                    max_age_ms=bundle.app.screenshot.max_age_ms,
                    max_bytes=bundle.app.screenshot.max_bytes,
                )
            except Exception:
                logger.exception("startup screenshot pruning failed")
        for camera in bundle.cameras:
            if camera.enabled:
                source = create_source(camera)
                sources.append(source)
                status.update_camera(camera.id, source.health())

        token = os.environ.get(bundle.app.api.token_env) or None
        api = ApiServer(
            store=store,
            host=bundle.app.api.host,
            port=bundle.app.api.port,
            token=token,
            status_provider=status_provider,
        )
        api.start()

        outbox_worker: OutboxWorker | None = None
        if bundle.mqtt.enabled:
            # Do not couple detection startup to broker availability. The
            # sender reconnects lazily and failed publishes stay in outbox.
            mqtt_sender = PahoMqttSender(bundle.mqtt)
            outbox_worker = OutboxWorker(store, mqtt_sender)

            def outbox_loop() -> None:
                while not outbox_stop.wait(bundle.app.runtime.outbox_interval_ms / 1000):
                    outbox_worker.process_once(int(time.time() * 1000))

            outbox_thread = threading.Thread(
                target=outbox_loop,
                name="shelf-outbox",
                daemon=True,
            )
            outbox_thread.start()

        deadline = time.monotonic() + duration_sec if duration_sec is not None else None
        while not stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            for source in sources:
                frame = source.read()
                try:
                    status.update_camera(source.camera_id, source.health())
                except Exception as exc:
                    status.update_camera(
                        source.camera_id,
                        {"connected": False, "last_error": str(exc)},
                    )
                if frame is None:
                    continue
                try:
                    detections = engine.infer(frame)
                    events = pipeline.process_frame(frame, detections)
                    status.mark_frame()
                    if events:
                        status.mark_events(len(events))
                except Exception as exc:
                    status.mark_backend_error(str(exc))
                if stop.wait(0.2):
                    break
        return 0
    finally:
        outbox_stop.set()
        if outbox_thread is not None:
            outbox_thread.join(timeout=5)
        if mqtt_sender is not None:
            mqtt_sender.close()
        if api is not None:
            api.stop()
        for source in sources:
            source.close()
        engine.release()
        store.close()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
