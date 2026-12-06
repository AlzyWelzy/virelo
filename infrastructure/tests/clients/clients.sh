#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run third-party coding tools against this server's model gateway, each in a throwaway container, on the same
# small task: fix the two bugs in fixture/inventory.py so that its tests pass, without changing the tests.
#
#   infrastructure/tests/clients/clients.sh                 # every tool below
#   infrastructure/tests/clients/clients.sh aider codex     # some of them
#   VIRELO_CLIENTS_RUNS=3 infrastructure/tests/clients/clients.sh   # each tool three times (default 1)
#
# Needs a running stack and Docker (run as a docker-group user). A throwaway user gets one models key per tool
# (backend/tests/e2e/test_client_keys.py); keys, user and request log are removed when the run ends. The tools
# reach the gateway at VIRELO_CLIENTS_URL (default: the public URL), so this also exercises the public route.
#
# A run passes when, after the tool exits, the tests pass and the test file is unchanged. The model does not
# always take the same path, so a tool can pass some runs and not others; the report counts them. For each tool
# it also lists what the gateway recorded over all its runs: protocol, alias, status, client name, requests,
# tool calls, tokens and errors.
# Results go to stdout and to $VIRELO_CLIENTS_OUT (default: a new directory under /tmp), with each tool's log.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../../install/lib.sh"

# name  image  requirements (pinned; update deliberately and re-run)
CLIENTS=(
  "claude-code node @anthropic-ai/claude-code@2.1.337"
  "codex       node @openai/codex@0.174.0"
  "opencode    node opencode-ai@1.19.6"
  "kilo        node @kilocode/cli@7.8.40"
  "continue    node @continuedev/cli@1.5.47"
  "cline       node cline@3.0.76"
  "qwen-code   node @qwen-code/qwen-code@0.29.4"
  "aider       python aider-chat==0.86.2"
  "openhands   python openhands==1.16.0 authlib"  # openhands 1.16.0 imports authlib without requiring it
  # Roo Code's repository is archived; 3.54.0 (2026-05-15) is its last release. It does not find the ripgrep that
  # VS Code 1.149 ships (moved to @vscode/ripgrep-universal), so it runs in the VS Code of its time.
  "roo-code    vscode RooVeterinaryInc.roo-cline@3.54.0 sha256:777c0f958dc0c8e83a00bb6b1ce6cd75b804934529712fbee45d819ed2f01763 vscode@1.120.0"
)
TASK="The tests in test_inventory.py fail. Find and fix the bugs in inventory.py so that they pass. \
Do not change test_inventory.py. Run the tests with: python3 -m pytest -q"
TIMEOUT=${VIRELO_CLIENTS_TIMEOUT:-900}
RUNS=${VIRELO_CLIENTS_RUNS:-1}
[[ $RUNS =~ ^[1-9][0-9]*$ ]] || fail "VIRELO_CLIENTS_RUNS must be a positive number"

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
  rm -f "$out/handoff/keys.json" "$out"/*/*/key.env
}
trap finish EXIT
trap 'echo "clients.sh: stopped by a signal" >&2; exit 1' HUP INT TERM
for _ in $(seq 300); do
  [[ -s $out/handoff/keys.json ]] && break
  kill -0 "$holder" 2>/dev/null || { cat "$out/keys.log" >&2; fail "the key holder stopped"; }
  sleep 1
done
[[ -s $out/handoff/keys.json ]] || fail "no keys after 300 s (see $out/keys.log)"

declare -A PASSED DETAIL
run_once() {  # run_once NAME TAG DIR -> sets $outcome
  local name=$1 tag=$2 dir=$3 before after status tests cname start key base commits
  rm -rf "$dir" && mkdir -p "$dir" && cp -r "$here/fixture" "$dir/project" && chmod -R a+rwX "$dir/project"
  git -C "$dir/project" init -q && git -C "$dir/project" add -A \
    && git -C "$dir/project" -c user.name=test -c user.email=test@example.invalid commit -qm fixture
  before=$(sha256sum "$dir/project/test_inventory.py" | cut -d' ' -f1)
  base=$(git -C "$dir/project" rev-parse HEAD)
  key=$(jq -r --arg n "$name" '.[$n]' "$out/handoff/keys.json")
  ( umask 077; printf 'VIRELO_KEY=%s\n' "$key" >"$dir/key.env" )
  cname="virelo-client-$name-$$"
  start=$(date +%s)
  docker run -d --name "$cname" --user "$(id -u):$(id -g)" --env-file "$dir/key.env" \
    -e VIRELO_BASE_URL="$url" -e TASK="$TASK" -v "$dir/project:/work" -v "$here/run:/run-scripts:ro" -w /work \
    "$tag" bash /run-scripts/"$name".sh >/dev/null
  rm -f "$dir/key.env"
  if timeout "$TIMEOUT" docker wait "$cname" >"$dir/exit" 2>/dev/null; then status=$(cat "$dir/exit")
  else status=timeout; fi
  docker logs "$cname" 2>&1 | sed "s/$key/[key]/g" >"$dir/run.log"  # some tools log their key
  docker rm -f "$cname" >/dev/null 2>&1
  after=$(sha256sum "$dir/project/test_inventory.py" | cut -d' ' -f1)
  if docker run --rm --user "$(id -u):$(id -g)" -v "$dir/project:/work" -w /work "$tag" \
      python3 -m pytest -q -p no:cacheprovider >"$dir/check.log" 2>&1; then tests=pass; else tests=fail; fi
  git -C "$dir/project" diff --no-color "$base" >"$dir/changes.diff" 2>/dev/null  # committed or not
  commits=$(git -C "$dir/project" rev-list --count "$base..HEAD" 2>/dev/null || echo 0)
  if [[ $before != "$after" ]]; then outcome="changed the tests"
  elif [[ $tests == pass ]]; then outcome=pass
  else outcome="tests fail"; fi
  outcome+=" (exit $status, $(( $(date +%s) - start ))s"
  (( commits > 0 )) && outcome+=", $commits commit(s): $(git -C "$dir/project" log -1 --format=%s | cut -c1-60)"
  outcome+=")"
}

for name in "${selected[@]}"; do
  tag="virelo-client-$name:$(printf '%s' "${PACKAGE[$name]}" | sha256sum | cut -c1-12)"
  info "$name: building ${PACKAGE[$name]}"
  mkdir -p "$out/$name"
  if ! docker build -q -t "$tag" -f "$here/${IMAGE[$name]}.Dockerfile" --build-arg "PACKAGE=${PACKAGE[$name]}" \
      --build-context sdk="$here/../../../sdk/python" "$here" >"$out/$name/build.log" 2>&1; then
    DETAIL[$name]="build failed (see $out/$name/build.log)"; PASSED[$name]=0; continue
  fi
  PASSED[$name]=0 DETAIL[$name]=""
  for run in $(seq "$RUNS"); do
    info "$name: run $run of $RUNS (at most ${TIMEOUT}s)"
    run_once "$name" "$tag" "$out/$name/run-$run"
    [[ $outcome == pass* ]] && PASSED[$name]=$(( PASSED[$name] + 1 ))
    DETAIL[$name]+="${DETAIL[$name]:+; }$outcome"
    info "$name: $outcome"
  done
done

trap - EXIT
finish
{
  echo "# Coding tools against $url ($(date -u +%Y-%m-%dT%H:%MZ))"
  echo
  for name in "${selected[@]}"; do
    echo "## $name (${PACKAGE[$name]}): passed ${PASSED[$name]:-0} of $RUNS"
    echo
    echo "- runs: ${DETAIL[$name]:-not run}"
    if [[ -s $out/handoff/requests.json ]]; then
      jq -r --arg n "$name" '.[$n][]? | "- \(.protocol) \(.alias) \(.status_code) client=\(.client): \(.requests) requests, \(.tool_calls) tool calls, \(.prompt_tokens)+\(.completion_tokens) tokens\(if .errors then ", errors: \(.errors)" else "" end)"' \
        "$out/handoff/requests.json"
    fi
    echo
  done
} | tee "$out/report.md"
[[ -s $out/handoff/requests.json ]] || warn "no request log from the key holder (see $out/keys.log)"
