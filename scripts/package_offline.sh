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
mkdir -p "$WORK/images" "$WORK/config" "$WORK/docker" "$WORK/docs" "$WORK/deploy" "$WORK/scripts" "$WORK/weights"
docker save "$IMAGE" -o "$WORK/images/rt-fde-shelf-inspect-$VERSION.tar"
cp -a "$ROOT/weights/." "$WORK/weights/"
printf 'SHELF_IMAGE_TAG=%s\n' "$VERSION" >"$WORK/release.env"
cp -a "$ROOT/config/." "$WORK/config/"
cp -a "$ROOT/docker/." "$WORK/docker/"
cp -a "$ROOT/docs/." "$WORK/docs/"
cp -a "$ROOT/deploy/." "$WORK/deploy/"
cp -a \
  "$ROOT/scripts/preflight.sh" \
  "$ROOT/scripts/install_offline.sh" \
  "$ROOT/scripts/healthcheck.sh" \
  "$ROOT/scripts/export_logs.sh" \
  "$ROOT/scripts/backup.sh" \
  "$ROOT/scripts/export_yolo_onnx.py" \
  "$ROOT/scripts/rehearse_compose_update.py" \
  "$ROOT/scripts/rtsp_test_server.py" \
  "$ROOT/scripts/rtsp_e2e_soak.py" \
  "$ROOT/scripts/multi_rtsp_fault_soak.py" \
  "$WORK/scripts/"
cp -a \
  "$ROOT/README.md" \
  "$ROOT/LICENSE" \
  "$ROOT/THIRD_PARTY_NOTICES.md" \
  "$ROOT/.env.example" \
  "$ROOT/requirements-runtime.txt" \
  "$WORK/"
if [ -n "${SHELF_RELEASE_PRIVATE_KEY:-}" ]; then
  test -f "$SHELF_RELEASE_PRIVATE_KEY" || {
    echo "private key not found: $SHELF_RELEASE_PRIVATE_KEY" >&2
    exit 2
  }
  PRIVATE_KEY="$(realpath "$SHELF_RELEASE_PRIVATE_KEY")"
  printf 'SHELF_SIGNED=1\n' >>"$WORK/release.env"
  docker run --rm --network none \
    --user "$(id -u):$(id -g)" \
    -v "$WORK:/release" \
    -v "$PRIVATE_KEY:/release-signing-key.pem:ro" \
    "$IMAGE" shelf-inspect release sign \
      --bundle-dir /release \
      --version "$VERSION" \
      --private-key /release-signing-key.pem \
      --output /release/manifest.json
fi
(
  cd "$WORK"
  find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum >SHA256SUMS
)
tar -C "$WORK" -czf "$OUT_DIR/rt-fde-shelf-inspect-$VERSION-offline.tar.gz" .
echo "package: $OUT_DIR/rt-fde-shelf-inspect-$VERSION-offline.tar.gz"
