#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Load test of the model gateway (infrastructure/tests/gateway_load.py): streamed chat and autocomplete at
# 1, 2, 4, 8, 16 and 32 requests at once, spread over several throwaway users, through the public URL.
#
#   infrastructure/tests/gateway-load.sh
#   VIRELO_LOAD_USERS=8 VIRELO_LOAD_LEVELS=1,8,32 VIRELO_LOAD_ENDPOINTS=chat infrastructure/tests/gateway-load.sh
#   infrastructure/tests/gateway-load.sh --local   # through this server's Traefik, without the public route
#
# Needs a running stack and Docker. The users and their models-only keys are made by
# backend/tests/e2e/test_sdk_handoff.py and removed when the run ends. Results: stdout and $out/run.log.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../install/lib.sh"

url=${VIRELO_LIVE_BASE_URL:-$(env_get VIRELO_PUBLIC_URL)}
[[ -n $url ]] || fail "no public URL in .env; set VIRELO_LIVE_BASE_URL"
target=$url host="" net=()
if [[ ${1:-} == --local ]]; then  # Traefik listens on 127.0.0.1:VIRELO_HTTP_PORT and routes by host name
  host=${url#*://}; host=${host%%/*}
  port=$(env_get VIRELO_HTTP_PORT); target="http://127.0.0.1:${port:-8080}" net=(--network host)
fi
out=$(mktemp -d /tmp/virelo-gateway-load.XXXXXX)
mkdir -p "$out/handoff" && chmod 700 "$out"
info "Server: $url  Logs: $out"

VIRELO_E2E_HANDOFF="$out/handoff" VIRELO_E2E_HANDOFF_USERS="${VIRELO_LOAD_USERS:-8}" \
  "$here/e2e.sh" tests/e2e/test_sdk_handoff.py >"$out/holder.log" 2>&1 &
holder=$!
finish() {
  touch "$out/handoff/done"
  wait "$holder" 2>/dev/null
  rm -f "$out/handoff/live.json" "$out/keys.env"
}
trap finish EXIT
trap 'echo "gateway-load.sh: stopped by a signal" >&2; exit 1' HUP INT TERM
for _ in $(seq 900); do
  [[ -s $out/handoff/live.json ]] && break
  kill -0 "$holder" 2>/dev/null || { cat "$out/holder.log" >&2; fail "the account holder stopped"; }
  sleep 1
done
[[ -s $out/handoff/live.json ]] || fail "no accounts after 900 s (see $out/holder.log)"

( umask 077; jq -r '"VIRELO_LOAD_KEYS=\(.load_keys | join(","))"' "$out/handoff/live.json" >"$out/keys.env" )
mask=$(jq -r '.load_keys | map("s/" + . + "/[key]/g") | join(";")' "$out/handoff/live.json")
status=0
docker run --rm "${net[@]}" --user "$(id -u):$(id -g)" --env-file "$out/keys.env" -e VIRELO_LIVE_BASE_URL="$target" \
  -e VIRELO_LOAD_HOST="$host" \
  -e VIRELO_LOAD_LEVELS -e VIRELO_LOAD_ROUNDS -e VIRELO_LOAD_CHAT_TOKENS -e VIRELO_LOAD_ENDPOINTS \
  -v "$here/gateway_load.py:/gateway_load.py:ro" -w /tmp python:3.12-slim-bookworm \
  sh -c 'python3 -m venv /tmp/v && /tmp/v/bin/pip install -q --no-cache-dir --disable-pip-version-check httpx==0.28.1 && /tmp/v/bin/python /gateway_load.py' \
  2>&1 | sed -e "$mask" | tee "$out/run.log"
status=${PIPESTATUS[0]}
rm -f "$out/keys.env"
exit "$status"
