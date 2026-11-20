#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

export LD_LIBRARY_PATH="$HERE/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
if [[ -f "$HERE/certs/ca-certificates.crt" ]]; then
  export CURL_CA_BUNDLE="$HERE/certs/ca-certificates.crt"
  export SSL_CERT_FILE="$HERE/certs/ca-certificates.crt"
fi

exec "$HERE/bin/minutes-agent-c" "$@"
