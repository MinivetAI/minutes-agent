#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
C_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT_DIR="$(cd "$C_DIR/.." && pwd)"

IMAGE="${IMAGE:-minutes-agent-c:bundle}"
OUT_NAME="minutes-agent-c.dist"
OUT_DIR="$SCRIPT_DIR/$OUT_NAME"
TARBALL="$PROJECT_DIR/minutes-agent-c-linux-x86_64.tar.gz"

command -v docker >/dev/null 2>&1 || {
  echo "ERROR: Docker is required on the build machine." >&2
  exit 1
}
command -v tar >/dev/null 2>&1 || {
  echo "ERROR: tar is required on the build machine." >&2
  exit 1
}

echo ">> Building the Debian 12 Linux x86_64 C runtime image..."
docker build --platform linux/amd64 -f "$C_DIR/Dockerfile" -t "$IMAGE" "$C_DIR"

echo ">> Collecting executable, shared libraries, and runtime files..."
rm -rf "$OUT_DIR" "$TARBALL"
mkdir -p "$OUT_DIR/bin" "$OUT_DIR/lib" "$OUT_DIR/resources" "$OUT_DIR/certs"
cp "$SCRIPT_DIR/run-minutes-agent-bundle.sh" "$OUT_DIR/minutes-agent-c"
cp "$SCRIPT_DIR/test-all-tasks.sh" "$OUT_DIR/test-all-tasks.sh"
cp "$SCRIPT_DIR/README-linux-x86_64.md" "$OUT_DIR/README.md"
cp "$C_DIR/docs/MINUTES_AGENT_DEPLOYMENT.md" "$OUT_DIR/DEPLOYMENT.md"
chmod +x "$OUT_DIR/minutes-agent-c" "$OUT_DIR/test-all-tasks.sh"

docker run --rm --platform linux/amd64 \
  -v "$OUT_DIR:/out" \
  "$IMAGE" \
  sh -lc '
    set -eu
    cp /src/dist/minutes-agent-c /out/bin/minutes-agent-c
    cp -R /src/dist/resources/. /out/resources/
    cp /etc/ssl/certs/ca-certificates.crt /out/certs/ca-certificates.crt

    ldd /src/dist/minutes-agent-c |
      awk '\''{ for (i=1; i<=NF; i++) if ($i ~ /^\//) print $i }'\'' |
      sort -u |
      while read -r lib; do
        base="$(basename "$lib")"
        case "$base" in
          ld-linux-*|libc.so.*|libm.so.*)
            continue
            ;;
        esac
        cp -L "$lib" "/out/lib/$base"
      done
  '

echo ">> Verifying the bundle in a clean Debian 12 runtime..."
docker run --rm --platform linux/amd64 \
  -v "$OUT_DIR:/opt/minutes-agent-c.dist:ro" \
  debian:12-slim \
  /opt/minutes-agent-c.dist/minutes-agent-c --list-tasks >/dev/null

echo ">> Packaging $TARBALL ..."
tar -czf "$TARBALL" -C "$SCRIPT_DIR" "$OUT_NAME"

echo "Bundle ready:"
echo "  Directory: $OUT_DIR"
echo "  Tarball:   $TARBALL"
