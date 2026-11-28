#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
python3 -m compileall -q src tests scripts/export_yolo_onnx.py
python3 -m pytest -q
python3 -m shelf_inspect check --config config
python3 -m shelf_inspect demo --config config >/dev/null
if command -v ruff >/dev/null 2>&1; then
  ruff check src tests scripts/export_yolo_onnx.py
fi
echo "checks: ok"
