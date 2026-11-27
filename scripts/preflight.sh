#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE="${1:-mock}"

fail() {
  echo "preflight: $*" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || fail "docker is not installed"
docker compose version >/dev/null 2>&1 || fail "docker compose plugin is not installed"

for file in \
  app_config.json camera_config.json alarm_config.json mqtt_config.json \
  backend_config.json scheduler_config.json ops_config.json; do
  test -f "$ROOT/config/$file" || fail "missing config/$file"
done

case "$PROFILE" in
  mock|onnx_pc)
    ;;
  rk3588)
    test -e /dev/rknpu || fail "/dev/rknpu is required for the RK3588 profile"
    ;;
  ascend310b)
    test -e /dev/davinci0 || fail "/dev/davinci0 is required for the Ascend profile"
    ;;
  *)
    fail "unknown profile: $PROFILE (expected mock, onnx_pc, rk3588 or ascend310b)"
    ;;
esac

free_kb="$(df -Pk "$ROOT" | awk 'NR==2 {print $4}')"
if [ "${free_kb:-0}" -lt 1048576 ]; then
  fail "less than 1 GiB free disk space"
fi

COMPOSE=(docker compose)
if [ -f "$ROOT/.env" ]; then
  COMPOSE+=(--env-file "$ROOT/.env")
fi
COMPOSE+=(-f "$ROOT/docker/docker-compose.yml")
"${COMPOSE[@]}" config --quiet
echo "preflight: ok (profile=$PROFILE, root=$ROOT)"
