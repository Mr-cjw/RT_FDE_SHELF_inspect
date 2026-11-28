#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DURATION="${1:-${SHELF_SOAK_SECONDS:-1800}}"
PROFILE="${2:-}"
SAMPLE_SECONDS="${SHELF_SOAK_SAMPLE_SECONDS:-30}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${SHELF_SOAK_DIR:-$ROOT/logs/soak-$STAMP}"
mkdir -p "$OUT_DIR"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
PYTHON="${PYTHON:-python3}"
ARGS=(serve --config "$ROOT/config" --duration-sec "$DURATION")
if [ -n "$PROFILE" ]; then
  ARGS+=(--profile "$PROFILE")
fi
"$PYTHON" -m shelf_inspect "${ARGS[@]}" >"$OUT_DIR/service.log" 2>&1 &
PID=$!
cleanup() {
  if kill -0 "$PID" 2>/dev/null; then
    kill -TERM "$PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT
SAMPLES="$OUT_DIR/samples.ndjson"
: >"$SAMPLES"
while kill -0 "$PID" 2>/dev/null; do
  if command -v curl >/dev/null 2>&1; then
    health="$(curl --fail --silent --max-time 3 http://127.0.0.1:8080/healthz 2>/dev/null || true)"
  else
    health="$(python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).read().decode())" 2>/dev/null || true)"
  fi
  rss_kb="$(ps -o rss= -p "$PID" 2>/dev/null | tr -d ' ' || true)"
  python3 - "$SAMPLES" "$health" "${rss_kb:-0}" <<'PY'
import json
import sys
import time
path, health, rss = sys.argv[1:4]
record = {
    "sampled_at_ms": int(time.time() * 1000),
    "rss_kb": int(rss or 0),
    "health": json.loads(health) if health else None,
}
with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
PY
  sleep "$SAMPLE_SECONDS"
done
set +e
wait "$PID"
EXIT_CODE=$?
set -e
trap - EXIT
python3 - "$OUT_DIR" "$DURATION" "$PROFILE" "$EXIT_CODE" <<'PY'
import json
import sys
from pathlib import Path
out = Path(sys.argv[1])
samples = [json.loads(line) for line in (out / "samples.ndjson").read_text(encoding="utf-8").splitlines() if line]
summary = {
    "duration_sec": float(sys.argv[2]),
    "profile": sys.argv[3] or None,
    "exit_code": int(sys.argv[4]),
    "samples": len(samples),
    "last_health": samples[-1]["health"] if samples else None,
    "max_rss_kb": max((sample["rss_kb"] for sample in samples), default=0),
}
(out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False, indent=2))
PY
if [ "$EXIT_CODE" -ne 0 ]; then
  exit "$EXIT_CODE"
fi
