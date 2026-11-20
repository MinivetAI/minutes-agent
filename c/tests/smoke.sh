#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="${ROOT}/dist/minutes-agent-c"
PORT="${PORT:-18091}"

make -C "$ROOT" >/dev/null

"$BIN" --host 127.0.0.1 --port "$PORT" &
PID=$!
trap 'kill "$PID" >/dev/null 2>&1 || true' EXIT

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

curl -fsS "http://127.0.0.1:${PORT}/" | grep -q "Flipkart Minutes"
curl -fsS "http://127.0.0.1:${PORT}/openapi.json" | grep -q '"/v1/llm/enrich/dimension-summary"'
curl -fsS "http://127.0.0.1:${PORT}/openapi.json" | grep -q '"/v1/llm/enrich/purchase-behavior-summary"'
curl -fsS "http://127.0.0.1:${PORT}/openapi.json" | grep -q '"/v1/llm/knowledge/fetch-product"'
curl -fsS "http://127.0.0.1:${PORT}/openapi.json" | grep -q '"/v1/llm/enrich/product-paragraph"'
code="$(curl -s -o /tmp/minutes-agent-c-smoke.json -w '%{http_code}' \
  -X POST "http://127.0.0.1:${PORT}/v1/llm/enrich/dimension-summary" \
  -H 'Content-Type: application/json' \
  -d '{}')"
test "$code" = "422"
grep -q "missing required field" /tmp/minutes-agent-c-smoke.json

echo "minutes-agent-c smoke OK"
