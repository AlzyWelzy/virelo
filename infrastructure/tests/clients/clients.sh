#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run third-party coding tools against this server's model gateway, each in a throwaway container, on the same
# small task: fix the two bugs in fixture/inventory.py so that its tests pass, without changing the tests.
#
#   infrastructure/tests/clients/clients.sh                 # every tool below
#   infrastructure/tests/clients/clients.sh aider codex     # some of them
#
# Needs a running stack and Docker (run as a docker-group user). A throwaway user gets one models key per tool
# (backend/tests/e2e/test_client_keys.py); keys, user and request log are removed when the run ends. The tools
# reach the gateway at VIRELO_CLIENTS_URL (default: the public URL), so this also exercises the public route.
#
# A tool passes when, after it exits, the tests pass and the test file is unchanged. For each tool the report
# lists what the gateway recorded: protocol, alias, status, client name, requests, tool calls and errors.
# Results go to stdout and to $VIRELO_CLIENTS_OUT (default: a new directory under /tmp), with each tool's log.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../../install/lib.sh"

# name  image  package (pinned; update deliberately and re-run)
CLIENTS=(
  "claude-code node @anthropic-ai/claude-code@2.1.337"
  "codex       node @openai/codex@0.174.0"
  "opencode    node opencode-ai@1.19.6"
  "kilo        node @kilocode/cli@7.8.40"
  "continue    node @continuedev/cli@1.5.47"
  "cline       node cline@3.0.76"
  "qwen-code   node @qwen-code/qwen-code@0.29.4"
  "aider       python aider-chat==0.86.2"
  "openhands   python openhands==1.16.0"
)
TASK="The tests in test_inventory.py fail. Find and fix the bugs in inventory.py so that they pass. \
Do not change test_inventory.py. Run the tests with: python3 -m pytest -q"
TIMEOUT=${VIRELO_CLIENTS_TIMEOUT:-900}

declare -A IMAGE PACKAGE
order=()
for line in "${CLIENTS[@]}"; do
  read -r name image package <<<"$line"
  IMAGE[$name]=$image PACKAGE[$name]=$package order+=("$name")
done
selected=("$@")
(( ${#selected[@]} )) || selected=("${order[@]}")
for name in "${selected[@]}"; do
  [[ -n ${IMAGE[$name]:-} ]] || fail "unknown tool '$name' (known: ${order[*]})"
done

url=${VIRELO_CLIENTS_URL:-$(env_get VIRELO_PUBLIC_URL)}
[[ -n $url ]] || fail "no public URL in .env; set VIRELO_CLIENTS_URL"
out=${VIRELO_CLIENTS_OUT:-$(mktemp -d /tmp/virelo-clients.XXXXXX)}
mkdir -p "$out/handoff" && chmod 700 "$out"
info "Gateway: $url  Results: $out"

# A throwaway user and its keys, held by an e2e test until this script writes handoff/done.
VIRELO_E2E_HANDOFF="$out/handoff" VIRELO_E2E_CLIENTS=$(IFS=,; echo "${selected[*]}") \
  "$here/../e2e.sh" tests/e2e/test_client_keys.py >"$out/keys.log" 2>&1 &
holder=$!
finish() {
  touch "$out/handoff/done"
  wait "$holder" 2>/dev/null
  rm -f "$out/handoff/keys.json" "$out"/*/key.env
}
trap finish EXIT
for _ in $(seq 300); do
  [[ -s $out/handoff/keys.json ]] && break
  kill -0 "$holder" 2>/dev/null || { cat "$out/keys.log" >&2; fail "the key holder stopped"; }
  sleep 1
done
[[ -s $out/handoff/keys.json ]] || fail "no keys after 300 s (see $out/keys.log)"

declare -A RESULT VERSION SECONDS_TAKEN
for name in "${selected[@]}"; do
  dir="$out/$name"
  mkdir -p "$dir" && cp -r "$here/fixture" "$dir/project" && chmod -R a+rwX "$dir/project"
  git -C "$dir/project" init -q && git -C "$dir/project" add -A \
    && git -C "$dir/project" -c user.name=test -c user.email=test@example.invalid commit -qm fixture
  before=$(sha256sum "$dir/project/test_inventory.py" | cut -d' ' -f1)
  tag="virelo-client-$name:$(printf '%s' "${PACKAGE[$name]}" | sha256sum | cut -c1-12)"
  info "$name: building ${PACKAGE[$name]}"
  if ! docker build -q -t "$tag" -f "$here/${IMAGE[$name]}.Dockerfile" --build-arg "PACKAGE=${PACKAGE[$name]}" \
      "$here" >"$dir/build.log" 2>&1; then
    RESULT[$name]="build failed"; continue
  fi
  ( umask 077; jq -r --arg n "$name" '"VIRELO_KEY=" + .[$n]' "$out/handoff/keys.json" >"$dir/key.env" )
  info "$name: running (at most ${TIMEOUT}s)"
  cname="virelo-client-$name-$$"
  start=$(date +%s)
  docker run -d --name "$cname" --user "$(id -u):$(id -g)" --env-file "$dir/key.env" \
    -e VIRELO_BASE_URL="$url" -e TASK="$TASK" -v "$dir/project:/work" -v "$here/run:/run-scripts:ro" -w /work \
    "$tag" bash /run-scripts/"$name".sh >/dev/null
  rm -f "$dir/key.env"
  if timeout "$TIMEOUT" docker wait "$cname" >"$dir/exit" 2>/dev/null; then status=$(cat "$dir/exit")
  else status=timeout; fi
  SECONDS_TAKEN[$name]=$(( $(date +%s) - start ))
  docker logs "$cname" >"$dir/run.log" 2>&1
  docker rm -f "$cname" >/dev/null 2>&1
  VERSION[$name]=$(grep -m1 -oE '[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.+-]*' "$dir/run.log" || echo "?")
  after=$(sha256sum "$dir/project/test_inventory.py" | cut -d' ' -f1)
  if docker run --rm --user "$(id -u):$(id -g)" -v "$dir/project:/work" -w /work "$tag" \
      python3 -m pytest -q -p no:cacheprovider >"$dir/check.log" 2>&1; then tests=pass; else tests=fail; fi
  git -C "$dir/project" diff --no-color >"$dir/changes.diff" 2>/dev/null
  if [[ $before != "$after" ]]; then RESULT[$name]="FAIL (changed the tests; exit $status)"
  elif [[ $tests == pass ]]; then RESULT[$name]="PASS (exit $status)"
  else RESULT[$name]="FAIL (tests fail; exit $status)"; fi
  info "$name: ${RESULT[$name]} in ${SECONDS_TAKEN[$name]}s"
done

trap - EXIT
finish
{
  echo "# Coding tools against $url ($(date -u +%Y-%m-%dT%H:%MZ))"
  echo
  for name in "${selected[@]}"; do
    echo "## $name ${PACKAGE[$name]} (reports ${VERSION[$name]:-?}): ${RESULT[$name]:-not run}${SECONDS_TAKEN[$name]:+, ${SECONDS_TAKEN[$name]}s}"
    if [[ -s $out/handoff/requests.json ]]; then
      jq -r --arg n "$name" '.[$n][]? | "- \(.protocol) \(.alias) \(.status_code) client=\(.client): \(.requests) requests, \(.tool_calls) tool calls, \(.prompt_tokens)+\(.completion_tokens) tokens\(if .errors then ", errors: \(.errors)" else "" end)"' \
        "$out/handoff/requests.json"
    fi
    echo
  done
} | tee "$out/report.md"
[[ -s $out/handoff/requests.json ]] || warn "no request log from the key holder (see $out/keys.log)"
