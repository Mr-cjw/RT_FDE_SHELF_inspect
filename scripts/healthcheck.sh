#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
URL="${SHELF_HEALTH_URL:-http://127.0.0.1:8080/healthz}"
if command -v curl >/dev/null 2>&1; then
  curl --fail --silent --show-error --max-time 5 "$URL"
else
  python3 - "$URL" <<'PY'
import sys
import urllib.request
with urllib.request.urlopen(sys.argv[1], timeout=5) as response:
    print(response.read().decode("utf-8"))
PY
fi
echo
COMPOSE=(docker compose)
if [ -f "$ROOT/.env" ]; then
  COMPOSE+=(--env-file "$ROOT/.env")
fi
COMPOSE+=(-f "$ROOT/docker/docker-compose.yml")
"${COMPOSE[@]}" ps
