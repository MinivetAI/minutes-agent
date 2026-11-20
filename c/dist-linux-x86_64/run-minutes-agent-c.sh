#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

if [[ -d "$HERE/lib" ]]; then
  export LD_LIBRARY_PATH="$HERE/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
if [[ -f "$HERE/certs/ca-certificates.crt" ]]; then
  export CURL_CA_BUNDLE="$HERE/certs/ca-certificates.crt"
  export SSL_CERT_FILE="$HERE/certs/ca-certificates.crt"
fi

if [[ -f ./minutes-agent-c.env ]]; then
  set -a
  # shellcheck disable=SC1091
  source ./minutes-agent-c.env
  set +a
fi

exec ./minutes-agent-c "$@"
