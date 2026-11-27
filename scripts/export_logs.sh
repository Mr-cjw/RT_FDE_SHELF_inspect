#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${SHELF_LOG_EXPORT:-$ROOT/logs/shelf-logs-$STAMP.txt}"
mkdir -p "$(dirname "$OUT")"
COMPOSE=(docker compose)
if [ -f "$ROOT/.env" ]; then
  COMPOSE+=(--env-file "$ROOT/.env")
fi
COMPOSE+=(-f "$ROOT/docker/docker-compose.yml")
"${COMPOSE[@]}" logs --no-color >"$OUT"
echo "logs: $OUT"
