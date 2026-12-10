#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run the Python SDK's and command line's live tests (sdk/python/tests/test_live.py, test_coding_live.py,
# test_cli_live.py, test_acp_remote_live.py) against
# this server, in a throwaway container, as a throwaway user.
#
#   infrastructure/tests/sdk-live.sh                # all of them
#   infrastructure/tests/sdk-live.sh -k coding      # any pytest arguments
#   VIRELO_LIVE_CHAT=0 infrastructure/tests/sdk-live.sh   # skip what needs the language model
#
# Needs a running stack and Docker (run as a docker-group user). The user, its API key and its coding project
# are made by backend/tests/e2e/test_sdk_handoff.py and removed when the run ends. The tests reach the server at
# VIRELO_LIVE_BASE_URL (default: the public URL), so this also exercises the public route.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../install/lib.sh"
sdk="$here/../../sdk/python"

url=${VIRELO_LIVE_BASE_URL:-$(env_get VIRELO_PUBLIC_URL)}
[[ -n $url ]] || fail "no public URL in .env; set VIRELO_LIVE_BASE_URL"
out=$(mktemp -d /tmp/virelo-sdk-live.XXXXXX)
mkdir -p "$out/handoff" && chmod 700 "$out"
info "Server: $url  Logs: $out"

VIRELO_E2E_HANDOFF="$out/handoff" "$here/e2e.sh" tests/e2e/test_sdk_handoff.py >"$out/holder.log" 2>&1 &
holder=$!
finish() {
  touch "$out/handoff/done"
  wait "$holder" 2>/dev/null
  rm -f "$out/handoff/live.json" "$out/key.env"
}
trap finish EXIT
trap 'echo "sdk-live.sh: stopped by a signal" >&2; exit 1' HUP INT TERM
for _ in $(seq 600); do
  [[ -s $out/handoff/live.json ]] && break
  kill -0 "$holder" 2>/dev/null || { cat "$out/holder.log" >&2; fail "the account holder stopped"; }
  sleep 1
done
[[ -s $out/handoff/live.json ]] || fail "no account after 600 s (see $out/holder.log)"

tag="virelo-sdk-live:$(cat "$sdk/pyproject.toml" "$here/clients/python.Dockerfile" "$0" | sha256sum | cut -c1-12)"
info "Building the test image"
docker build -q -t "$tag" -f "$here/clients/python.Dockerfile" --build-arg PACKAGE="pytest-asyncio==1.5.0 agent-client-protocol==1.1.0" \
  --build-context sdk="$sdk" "$here/clients" >"$out/build.log" 2>&1 || fail "build failed (see $out/build.log)"

( umask 077; jq -r '"VIRELO_LIVE_API_KEY=\(.key)\nVIRELO_LIVE_MODELS_KEY=\(.models_key)\nVIRELO_LIVE_CODE_PROJECT=\(.project)"' "$out/handoff/live.json" >"$out/key.env" )
key=$(jq -r .key "$out/handoff/live.json")
models_key=$(jq -r .models_key "$out/handoff/live.json")
status=0
docker run --rm --user "$(id -u):$(id -g)" --env-file "$out/key.env" -e VIRELO_LIVE_BASE_URL="$url" \
  -e VIRELO_LIVE_CHAT="${VIRELO_LIVE_CHAT:-1}" -e VIRELO_LIVE_SEARCH="${VIRELO_LIVE_SEARCH:-1}" \
  -v "$sdk/tests:/tests:ro" -w /tmp "$tag" \
  python3 -m pytest -q -p no:cacheprovider -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function -rs /tests/test_live.py /tests/test_coding_live.py /tests/test_cli_live.py /tests/test_acp_remote_live.py "$@" \
  2>&1 | sed -e "s/$key/[key]/g" -e "s/$models_key/[models key]/g" | tee "$out/run.log"
status=${PIPESTATUS[0]}
rm -f "$out/key.env"
exit "$status"
