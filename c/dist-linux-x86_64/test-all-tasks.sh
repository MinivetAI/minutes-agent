#!/usr/bin/env bash
set -uo pipefail

BASE_URL="${1:-http://localhost:8067}"
BASE_URL="${BASE_URL%/}"
CURL_MAX_TIME="${CURL_MAX_TIME:-180}"
RESPONSE_FILE="$(mktemp)"
PAYLOAD_FILE="$(mktemp)"
trap 'rm -f "$RESPONSE_FILE" "$PAYLOAD_FILE"' EXIT

passed=0
failed=0

run_task() {
  local name="$1"
  local path="$2"
  local payload="$3"
  local status curl_status=0

  printf '%s\n' "$payload" > "$PAYLOAD_FILE"
  status="$(curl -sS --connect-timeout 10 --max-time "$CURL_MAX_TIME" \
    -o "$RESPONSE_FILE" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    --data-binary "@$PAYLOAD_FILE" \
    "$BASE_URL$path")" || curl_status=$?

  if [[ "$curl_status" -eq 0 && "$status" == "200" ]]; then
    printf 'PASS %-32s HTTP %s\n' "$name" "$status"
    passed=$((passed + 1))
  else
    printf 'FAIL %-32s HTTP %s' "$name" "${status:-000}"
    if [[ -s "$RESPONSE_FILE" ]]; then
      printf ' - '
      head -c 500 "$RESPONSE_FILE"
    elif [[ "$curl_status" -ne 0 ]]; then
      printf ' - curl exit %s\n' "$curl_status"
    fi
    printf '\n'
    failed=$((failed + 1))
  fi
}

echo "Testing supported task routes at $BASE_URL"

run_task dimension_summary /v1/llm/enrich/dimension-summary \
  '{"dimensions":[{"key":"active_or_special_ingredients","value":["chilli","lemon","potato"]},{"key":"sweetener_type","value":["acesulfame_k","sucralose"]},{"key":"sugar_claim","value":["sugar_free"]},{"key":"craft_processes","value":["bilona"]}]}'

run_task purchase_behavior_summary /v1/llm/enrich/purchase-behavior-summary \
  '{"verticals":[{"vertical":"Dairy","products":[{"title":"Amul Taaza Toned Milk 1 L","type":"toned milk"},{"title":"Mother Dairy Full Cream Milk 1 L","type":"full cream milk"},{"title":"Amul Taaza Toned Milk 1 L","type":"toned milk"}]},{"vertical":"Snacks","products":[{"title":"Haldiram Aloo Bhujia","type":"namkeen"},{"title":"Potato Chips"}]},{"vertical":"Chocolates","products":[{"title":"Cadbury Dairy Milk Silk","type":"milk chocolate"}]}]}'

printf '\nResults: %s passed, %s failed, %s total\n' "$passed" "$failed" "$((passed + failed))"
if [[ "$failed" -ne 0 ]]; then
  exit 1
fi
