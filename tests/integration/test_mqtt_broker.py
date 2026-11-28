from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

import pytest

from shelf_inspect.config import MqttConfig
from shelf_inspect.models import AlarmEvent, AlarmEventType
from shelf_inspect.mqtt_client.sender import OutboxWorker, PahoMqttSender
from shelf_inspect.storage.sqlite_store import SqliteStore


def test_outbox_delivers_to_local_broker(tmp_path: Path) -> None:
    host = os.environ.get("SHELF_MQTT_TEST_HOST")
    if not host:
        pytest.skip("SHELF_MQTT_TEST_HOST is not configured")
    mqtt = pytest.importorskip("paho.mqtt.client")
    port = int(os.environ.get("SHELF_MQTT_TEST_PORT", "1883"))
    topic = f"tests/shelf/{uuid.uuid4().hex}"
    tls_enabled = os.environ.get("SHELF_MQTT_TEST_TLS") == "1"
    ca_certs = os.environ.get("SHELF_MQTT_TEST_CA", "")
    certfile = os.environ.get("SHELF_MQTT_TEST_CERT", "")
    keyfile = os.environ.get("SHELF_MQTT_TEST_KEY", "")
    received: list[tuple[str, bytes]] = []
    connected = threading.Event()
    message_received = threading.Event()

    subscriber = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"subscriber-{uuid.uuid4().hex}",
    )
    if tls_enabled:
        subscriber.tls_set(
            ca_certs=ca_certs or None,
            certfile=certfile or None,
            keyfile=keyfile or None,
        )

    def on_connect(_client, _userdata, _flags, _reason_code, _properties=None) -> None:
        subscriber.subscribe(topic, qos=1)
        connected.set()

    def on_message(_client, _userdata, message) -> None:
        received.append((message.topic, message.payload))
        message_received.set()

    subscriber.on_connect = on_connect
    subscriber.on_message = on_message
    subscriber.connect(host, port, keepalive=15)
    subscriber.loop_start()
    assert connected.wait(timeout=5)

    config = MqttConfig(
        enabled=True,
        host=host,
        port=port,
        client_id=f"publisher-{uuid.uuid4().hex}",
        username=None,
        password=None,
        topic_prefix="tests/shelf",
        summary_topic="tests/shelf/summary",
        qos=1,
        publish_timeout_ms=3000,
        outbox_ttl_ms=60000,
        outbox_retention_ms=604800000,
        tls_enabled=tls_enabled,
        ca_certs=ca_certs,
        certfile=certfile,
        keyfile=keyfile,
        tls_insecure=False,
    )
    sender = PahoMqttSender(config)
    store = SqliteStore(tmp_path / "shelf.sqlite3")
    try:
        now = int(time.time() * 1000)
        event = AlarmEvent(
            event_id=str(uuid.uuid4()),
            event_type=AlarmEventType.OPENED,
            incident_id=str(uuid.uuid4()),
            camera_id="cam",
            roi_id="roi",
            occurred_at_ms=now,
            state="alarm",
            confidence=0.9,
            model_version="test",
            config_hash="test",
        )
        store.record_event(event, topic, "test-site")
        worker = OutboxWorker(
            store,
            sender,
            site_id="test-site",
            summary_topic=config.summary_topic,
            ttl_ms=config.outbox_ttl_ms,
        )
        assert worker.process_once(now) == 1
        assert message_received.wait(timeout=5)
        assert received[0][0] == topic
        payload = json.loads(received[0][1])
        assert payload["event_id"] == event.event_id
    finally:
        sender.close()
        store.close()
        subscriber.loop_stop()
        subscriber.disconnect()
