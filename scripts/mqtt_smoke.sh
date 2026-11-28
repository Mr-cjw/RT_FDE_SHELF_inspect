#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="${SHELF_MQTT_TEST_CONTAINER:-shelf-mqtt-smoke}"
PORT="${SHELF_MQTT_TEST_PORT:-1883}"
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:1883" \
  -v "$ROOT/docker/mosquitto-test.conf:/mosquitto/config/mosquitto.conf:ro" \
  eclipse-mosquitto:2 >/dev/null
sleep 2
cd "$ROOT"
SHELF_MQTT_TEST_HOST=127.0.0.1 \
SHELF_MQTT_TEST_PORT="$PORT" \
PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m pytest -q tests/integration/test_mqtt_broker.py
