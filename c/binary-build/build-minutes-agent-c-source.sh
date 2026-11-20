#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${ROOT}/binary-build/minutes-agent-c-source.tar.gz"

cd "$ROOT/.."
tar \
  --exclude='c/dist' \
  --exclude='c/dist-linux-x86_64' \
  --exclude='c/binary-build/minutes-agent-c.dist' \
  --exclude='c/binary-build/minutes-agent-c-source.tar.gz' \
  --exclude='c/tools_generate_tasks.py' \
  --exclude='c/*.o' \
  -czf "$OUT" c

echo "Wrote $OUT"
