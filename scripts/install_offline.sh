#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUNDLE="${1:-}"
PROFILE="${2:-mock}"
INSTALL_DIR="${3:-${SHELF_INSTALL_DIR:-$ROOT}}"
[ -n "$BUNDLE" ] || { echo "usage: $0 <release.tar.gz> [profile] [install_dir]" >&2; exit 2; }
[ -f "$BUNDLE" ] || { echo "bundle not found: $BUNDLE" >&2; exit 2; }
WORK="$(mktemp -d "${TMPDIR:-/tmp}/shelf-release.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
tar -xzf "$BUNDLE" -C "$WORK"
if [ -f "$WORK/SHA256SUMS" ]; then
  (cd "$WORK" && sha256sum -c SHA256SUMS)
fi

IMAGE_TAG="0.1.0"
SHELF_SIGNED="0"
if [ -f "$WORK/release.env" ]; then
  # shellcheck disable=SC1090
  . "$WORK/release.env"
fi
for image in "$WORK"/images/*.tar; do
  [ -e "$image" ] || continue
  docker load -i "$image"
done

SIGNATURE_REQUIRED="${SHELF_REQUIRE_SIGNATURE:-0}"
if [ "$SHELF_SIGNED" = "1" ]; then
  SIGNATURE_REQUIRED=1
fi
if [ -f "$WORK/manifest.json" ] && [ -n "${SHELF_RELEASE_PUBLIC_KEY:-}" ]; then
  PUBLIC_KEY="$(realpath "$SHELF_RELEASE_PUBLIC_KEY")"
  test -f "$PUBLIC_KEY" || {
    echo "public key not found: $PUBLIC_KEY" >&2
    exit 1
  }
  docker run --rm --network none \
    --user "$(id -u):$(id -g)" \
    -v "$WORK:/release:ro" \
    -v "$PUBLIC_KEY:/release-public.pem:ro" \
    "rt-fde-shelf-inspect:$IMAGE_TAG" shelf-inspect release verify \
      --bundle-dir /release \
      --manifest /release/manifest.json \
      --public-key /release-public.pem
elif [ "$SIGNATURE_REQUIRED" = "1" ]; then
  echo "signed release is required, but manifest.json or SHELF_RELEASE_PUBLIC_KEY is missing" >&2
  exit 1
elif [ -f "$WORK/manifest.json" ]; then
  echo "warning: signed manifest present but SHELF_RELEASE_PUBLIC_KEY is not configured" >&2
fi

mkdir -p "$INSTALL_DIR"
for item in config docker docs deploy scripts weights; do
  if [ -d "$WORK/$item" ]; then
    if [ "$item" = "config" ] && [ -d "$INSTALL_DIR/config" ]; then
      # Preserve a live site configuration. Review and merge the packaged
      # defaults from config.new instead of silently overwriting ROI settings.
      mkdir -p "$INSTALL_DIR/config.new"
      cp -a "$WORK/config/." "$INSTALL_DIR/config.new/"
    else
      mkdir -p "$INSTALL_DIR/$item"
      cp -a "$WORK/$item/." "$INSTALL_DIR/$item/"
    fi
  fi
done
for file in README.md LICENSE THIRD_PARTY_NOTICES.md .env.example requirements-runtime.txt; do
  if [ -f "$WORK/$file" ]; then
    cp -a "$WORK/$file" "$INSTALL_DIR/$file"
  fi
done
mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/data/control" "$INSTALL_DIR/certs"

if [ "$(id -u)" -eq 0 ]; then
  APP_UID="${SUDO_UID:-10001}"
  APP_GID="${SUDO_GID:-10001}"
else
  APP_UID="$(id -u)"
  APP_GID="$(id -g)"
fi

if [ ! -f "$INSTALL_DIR/.env" ]; then
  python3 - "$INSTALL_DIR/.env" "$APP_UID" "$APP_GID" "$IMAGE_TAG" <<'PYGEN'
import secrets
import sys
from pathlib import Path
path = Path(sys.argv[1])
path.write_text(
    "\n".join(
        [
            f"SHELF_IMAGE_TAG={sys.argv[4]}",
            "SHELF_CONFIG_DIR=../config",
            "SHELF_WEIGHTS_DIR=../weights",
            f"SHELF_API_TOKEN={secrets.token_hex(32)}",
            f"SHELF_MQTT_USERNAME=shelf-{secrets.token_hex(4)}",
            f"SHELF_MQTT_PASSWORD={secrets.token_urlsafe(24)}",
            f"SHELF_UID={sys.argv[2]}",
            f"SHELF_GID={sys.argv[3]}",
            "",
        ]
    ),
    encoding="utf-8",
)
path.chmod(0o600)
PYGEN
else
  python3 - "$INSTALL_DIR/.env" "$IMAGE_TAG" <<'PYGEN'
import sys
from pathlib import Path
path = Path(sys.argv[1])
lines = path.read_text(encoding="utf-8").splitlines()
updated = False
for index, line in enumerate(lines):
    if line.startswith("SHELF_IMAGE_TAG="):
        lines[index] = f"SHELF_IMAGE_TAG={sys.argv[2]}"
        updated = True
if not updated:
    lines.append(f"SHELF_IMAGE_TAG={sys.argv[2]}")
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PYGEN
fi
if [ "$(id -u)" -eq 0 ]; then
  chown -R "$APP_UID:$APP_GID" "$INSTALL_DIR/data"
fi

"$INSTALL_DIR/scripts/preflight.sh" "$PROFILE"
COMPOSE=(docker compose --env-file "$INSTALL_DIR/.env" -f "$INSTALL_DIR/docker/docker-compose.yml")
"${COMPOSE[@]}" up -d
for _ in $(seq 1 60); do
  if command -v curl >/dev/null 2>&1; then
    healthy=0
    curl --fail --silent --max-time 2 http://127.0.0.1:8080/healthz >/dev/null 2>&1 || healthy=$?
  else
    healthy=0
    python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)" >/dev/null 2>&1 || healthy=$?
  fi
  if [ "$healthy" -eq 0 ]; then
    echo "install: healthy (env: $INSTALL_DIR/.env)"
    exit 0
  fi
  sleep 2
done
echo "install: service did not become healthy" >&2
"${COMPOSE[@]}" ps >&2 || true
exit 1
