# SPDX-License-Identifier: AGPL-3.0-or-later
# Minimal assertions for the shell script tests (no bats needed). Source it, call t_* and finish with t_done.
# shellcheck shell=bash

T_PASS=0; T_FAIL=0
t_eq() { # t_eq EXPECTED ACTUAL NAME
  if [[ $1 == "$2" ]]; then T_PASS=$((T_PASS + 1)); else T_FAIL=$((T_FAIL + 1)); printf 'FAIL %s\n  expected: %q\n  actual:   %q\n' "$3" "$1" "$2"; fi
}
t_ok() { # t_ok NAME COMMAND...
  local name=$1; shift
  if "$@"; then T_PASS=$((T_PASS + 1)); else T_FAIL=$((T_FAIL + 1)); echo "FAIL $name (command failed: $*)"; fi
}
t_not() { # t_not NAME COMMAND...
  local name=$1; shift
  if "$@"; then T_FAIL=$((T_FAIL + 1)); echo "FAIL $name (command succeeded: $*)"; else T_PASS=$((T_PASS + 1)); fi
}
t_contains() { # t_contains NEEDLE HAYSTACK NAME
  if [[ $2 == *"$1"* ]]; then T_PASS=$((T_PASS + 1)); else T_FAIL=$((T_FAIL + 1)); printf 'FAIL %s\n  %q not in:\n%s\n' "$3" "$1" "$2"; fi
}
t_skip() { echo "SKIP $*"; }
t_done() {
  echo "$(basename "$0"): $T_PASS passed, $T_FAIL failed"
  (( T_FAIL == 0 ))
}

# A scratch Virelo data dir and env file, so the libraries never touch /srv/virelo.
t_sandbox() {
  T_TMP=$(mktemp -d)
  export VIRELO_DATA_DIR=$T_TMP/srv VIRELO_ENV_FILE=$T_TMP/srv/config/virelo.env
  mkdir -p "$T_TMP/srv/config" "$T_TMP/bin"
  : >"$VIRELO_ENV_FILE"
  PATH=$T_TMP/bin:$PATH
  trap 'rm -rf "$T_TMP"' EXIT
}

# t_stub NAME SCRIPT: put a fake command first on PATH
t_stub() { printf '#!/usr/bin/env bash\n%s\n' "$2" >"$T_TMP/bin/$1"; chmod +x "$T_TMP/bin/$1"; }
