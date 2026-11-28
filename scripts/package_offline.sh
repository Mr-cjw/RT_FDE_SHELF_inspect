#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-0.1.0}"
OUT_DIR="${2:-$ROOT/dist}"
mkdir -p "$OUT_DIR"
docker build -f "$ROOT/docker/Dockerfile" -t "rt-fde-shelf-inspect:$VERSION" "$ROOT"
IMAGE="rt-fde-shelf-inspect:$VERSION"
docker image inspect "$IMAGE" >/dev/null
WORK="$(mktemp -d "${TMPDIR:-/tmp}/shelf-package.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/images" "$WORK/config" "$WORK/docker" "$WORK/docs" "$WORK/scripts" "$WORK/weights"
docker save "$IMAGE" -o "$WORK/images/rt-fde-shelf-inspect-$VERSION.tar"
cp -a "$ROOT/weights/." "$WORK/weights/"
printf 'SHELF_IMAGE_TAG=%s\n' "$VERSION" > "$WORK/release.env"
cp -a "$ROOT/config/." "$WORK/config/"
cp -a "$ROOT/docker/." "$WORK/docker/"
cp -a "$ROOT/docs/." "$WORK/docs/"
cp -a \
  "$ROOT/scripts/preflight.sh" \
  "$ROOT/scripts/install_offline.sh" \
  "$ROOT/scripts/healthcheck.sh" \
  "$ROOT/scripts/export_logs.sh" \
  "$ROOT/scripts/backup.sh" \
  "$WORK/scripts/"
cp -a "$ROOT/README.md" "$ROOT/LICENSE" "$ROOT/THIRD_PARTY_NOTICES.md" "$ROOT/.env.example" "$ROOT/requirements-runtime.txt" "$WORK/"
(
  cd "$WORK"
  find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
tar -C "$WORK" -czf "$OUT_DIR/rt-fde-shelf-inspect-$VERSION-offline.tar.gz" .
echo "package: $OUT_DIR/rt-fde-shelf-inspect-$VERSION-offline.tar.gz"
