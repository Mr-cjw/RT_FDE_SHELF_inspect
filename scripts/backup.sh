#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="${SHELF_BACKUP_DIR:-$ROOT/backups}"
mkdir -p "$BACKUP_DIR"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/shelf-backup.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/config" "$WORK/data"
cp -a "$ROOT/config/." "$WORK/config/"
if [ -f "$ROOT/data/shelf.sqlite3" ]; then
  python3 - "$ROOT/data/shelf.sqlite3" "$WORK/data/shelf.sqlite3" <<'PY'
import sqlite3
import sys
source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
source.close()
target.close()
PY
fi
tar -C "$WORK" -czf "$BACKUP_DIR/shelf-backup-$STAMP.tar.gz" .
sha256sum "$BACKUP_DIR/shelf-backup-$STAMP.tar.gz" > "$BACKUP_DIR/shelf-backup-$STAMP.tar.gz.sha256"
echo "backup: $BACKUP_DIR/shelf-backup-$STAMP.tar.gz"
