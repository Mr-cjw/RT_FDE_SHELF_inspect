#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="${SHELF_MQTT_TLS_CONTAINER:-shelf-mqtt-tls-smoke}"
PORT="${SHELF_MQTT_TLS_PORT:-8883}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/shelf-mqtt-tls.XXXXXX")"
chmod 755 "$WORK"
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -keyout "$WORK/ca.key" -out "$WORK/ca.crt" \
  -subj "/CN=ShelfTestCA" >/dev/null 2>&1
cat >"$WORK/server.ext" <<'EXT'
subjectAltName=DNS:localhost,IP:127.0.0.1
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EXT
openssl req -newkey rsa:2048 -nodes \
  -keyout "$WORK/server.key" -out "$WORK/server.csr" \
  -subj "/CN=localhost" >/dev/null 2>&1
openssl x509 -req -days 1 -in "$WORK/server.csr" \
  -CA "$WORK/ca.crt" -CAkey "$WORK/ca.key" -CAcreateserial \
  -out "$WORK/server.crt" -extfile "$WORK/server.ext" >/dev/null 2>&1
cat >"$WORK/client.ext" <<'EXT'
basicConstraints=CA:FALSE
keyUsage=digitalSignature
extendedKeyUsage=clientAuth
EXT
openssl req -newkey rsa:2048 -nodes \
  -keyout "$WORK/client.key" -out "$WORK/client.csr" \
  -subj "/CN=shelf-test-client" >/dev/null 2>&1
openssl x509 -req -days 1 -in "$WORK/client.csr" \
  -CA "$WORK/ca.crt" -CAkey "$WORK/ca.key" -CAcreateserial \
  -out "$WORK/client.crt" -extfile "$WORK/client.ext" >/dev/null 2>&1
chmod 644 "$WORK"/*.crt "$WORK"/*.key

cat >"$WORK/mosquitto.conf" <<'CONF'
listener 8883 0.0.0.0
allow_anonymous true
cafile /mosquitto/certs/ca.crt
certfile /mosquitto/certs/server.crt
keyfile /mosquitto/certs/server.key
require_certificate true
use_identity_as_username true
persistence false
log_dest stdout
CONF
chmod 644 "$WORK/mosquitto.conf"

docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8883" \
  -v "$WORK:/mosquitto/certs:ro" \
  -v "$WORK/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro" \
  eclipse-mosquitto:2 >/dev/null
sleep 2
cd "$ROOT"
SHELF_MQTT_TEST_HOST=localhost \
SHELF_MQTT_TEST_PORT="$PORT" \
SHELF_MQTT_TEST_TLS=1 \
SHELF_MQTT_TEST_CA="$WORK/ca.crt" \
SHELF_MQTT_TEST_CERT="$WORK/client.crt" \
SHELF_MQTT_TEST_KEY="$WORK/client.key" \
PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m pytest -q tests/integration/test_mqtt_broker.py
