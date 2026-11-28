from __future__ import annotations

import threading
from typing import Protocol

from shelf_inspect.config import MqttConfig
from shelf_inspect.storage.sqlite_store import SqliteStore


class MessageSender(Protocol):
    def publish(self, topic: str, payload: str) -> None: ...


class PahoMqttSender:
    def __init__(self, config: MqttConfig) -> None:
        self.config = config
        self.client = None
        self._lock = threading.RLock()

    def connect(self) -> None:
        with self._lock:
            if self.client is not None and self.client.is_connected():
                return
            if self.client is not None:
                self.client.loop_stop()
                self.client = None
            try:
                import paho.mqtt.client as mqtt
            except ImportError as exc:
                raise RuntimeError("MQTT is enabled but paho-mqtt is not installed") from exc
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=self.config.client_id,
                clean_session=False,
            )
            if self.config.username:
                client.username_pw_set(self.config.username, self.config.password)
            if self.config.tls_enabled:
                client.tls_set(
                    ca_certs=self.config.ca_certs or None,
                    certfile=self.config.certfile or None,
                    keyfile=self.config.keyfile or None,
                )
                client.tls_insecure_set(self.config.tls_insecure)
            try:
                client.connect(self.config.host, self.config.port, keepalive=30)
                client.loop_start()
            except Exception:
                client.loop_stop()
                client = None
                raise
            self.client = client

    def publish(self, topic: str, payload: str) -> None:
        with self._lock:
            if self.client is None or not self.client.is_connected():
                self.connect()
            assert self.client is not None
            info = self.client.publish(topic, payload, qos=self.config.qos)
        info.wait_for_publish(timeout=self.config.publish_timeout_ms / 1000)
        if not info.is_published():
            raise RuntimeError("MQTT publish did not complete")

    def close(self) -> None:
        with self._lock:
            if self.client is not None:
                self.client.disconnect()
                self.client.loop_stop()
                self.client = None


class OutboxWorker:
    def __init__(
        self,
        store: SqliteStore,
        sender: MessageSender,
        site_id: str | None = None,
        summary_topic: str | None = None,
        ttl_ms: int | None = None,
        retention_ms: int | None = None,
    ) -> None:
        self.store = store
        self.sender = sender
        self.site_id = site_id
        self.summary_topic = summary_topic
        self.ttl_ms = ttl_ms
        self.retention_ms = retention_ms

    def process_once(self, now_ms: int, limit: int = 50) -> int:
        if self.retention_ms:
            self.store.prune_outbox(now_ms, self.retention_ms)
        if self.site_id and self.summary_topic and self.ttl_ms:
            self.store.coalesce_outbox(
                now_ms=now_ms,
                ttl_ms=self.ttl_ms,
                site_id=self.site_id,
                summary_topic=self.summary_topic,
                limit=max(limit, 500),
            )
        sent = 0
        for row in self.store.pending_outbox(now_ms=now_ms, limit=limit):
            try:
                self.sender.publish(str(row["topic"]), str(row["payload_json"]))
            except Exception as exc:
                self.store.mark_failed(str(row["event_id"]), str(exc), now_ms)
            else:
                self.store.mark_sent(str(row["event_id"]), now_ms)
                sent += 1
        return sent
