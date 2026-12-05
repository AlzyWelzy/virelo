#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# restore.sh argument parsing and uninstall.sh --purge-data, against a scratch data directory with fake
# restic/docker/systemctl. Needs root (the scripts refuse to run otherwise), e.g. in a throwaway container:
#   docker run --rm -v "$PWD:/src:ro" -w /src ubuntu:24.04 bash infrastructure/tests/scripts/test_admin_scripts.sh
source "$(dirname "$0")/assert.sh"
if [[ $EUID -ne 0 ]]; then t_skip "test_admin_scripts.sh needs root (run it in a container)"; t_done; exit; fi
t_sandbox
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
LOG=$T_TMP/calls; : >"$LOG"
t_stub restic 'echo "restic $*" >>'"$LOG"'; [[ $1 == snapshots && $* == *missing* ]] && exit 1; exit 0'
t_stub docker 'echo "docker $*" >>'"$LOG"'; exit 0'
t_stub systemctl 'exit 0'
mkdir -p "$VIRELO_DATA_DIR/secrets" "$VIRELO_DATA_DIR/backups/restic" "$VIRELO_DATA_DIR/models/x" "$VIRELO_DATA_DIR/data/postgres"
echo pw >"$VIRELO_DATA_DIR/secrets/restic.password"; echo key >"$VIRELO_DATA_DIR/secrets/master.key"
echo VIRELO_PROFILES=gpu >"$VIRELO_ENV_FILE"

run() { bash "$ROOT/$1" "${@:2}" 2>&1; }

# restore.sh: flags in any position
out=$(run restore.sh --list); rc=$?
t_eq 0 "$rc" "restore --list"
t_contains "restic snapshots --tag virelo" "$(cat "$LOG")" "--list lists snapshots"
out=$(run restore.sh --yes missing); t_contains "snapshot missing not found" "$out" "--yes before the snapshot id"
out=$(run restore.sh missing -y); t_contains "snapshot missing not found" "$out" "-y after the snapshot id"
out=$(run restore.sh a b); t_contains "only one snapshot" "$out" "two snapshot ids refused"
out=$(run restore.sh --force a); t_contains "unknown option: --force" "$out" "unknown flag refused"
out=$(run restore.sh); t_contains "no snapshot given" "$out" "snapshot required"
out=$(run restore.sh --help); t_contains "usage:" "$out" "help"
mv "$VIRELO_ENV_FILE" "$T_TMP/env.bak"
out=$(run restore.sh --yes latest); t_contains "run sudo ./install.sh first" "$out" "fresh machine without an install"
mv "$T_TMP/env.bak" "$VIRELO_ENV_FILE"

# uninstall.sh refuses to purge something that is not a Virelo data directory
mkdir -p "$T_TMP/notvirelo/keep"
out=$(VIRELO_DATA_DIR=$T_TMP/notvirelo bash "$ROOT/uninstall.sh" --purge-everything --yes 2>&1)
t_contains "does not look like a Virelo data directory" "$out" "purge refuses a foreign directory"
t_ok "foreign directory untouched" test -d "$T_TMP/notvirelo/keep"
out=$(VIRELO_DATA_DIR=/ bash "$ROOT/uninstall.sh" --purge-everything --yes 2>&1)
t_contains "does not look like a Virelo data directory" "$out" "purge refuses /"

# uninstall.sh --purge-data keeps backups, models and the backup password
out=$(run uninstall.sh --purge-data --yes); rc=$?
t_eq 0 "$rc" "uninstall --purge-data ran"
t_ok "backups kept" test -d "$VIRELO_DATA_DIR/backups/restic"
t_ok "models kept" test -d "$VIRELO_DATA_DIR/models/x"
t_ok "backup password kept" test -s "$VIRELO_DATA_DIR/secrets/restic.password"
t_not "master key deleted" test -e "$VIRELO_DATA_DIR/secrets/master.key"
t_not "databases deleted" test -e "$VIRELO_DATA_DIR/data"
t_contains "Kept the backup password" "$out" "explains why the password stays"
t_contains "--profile gpu --profile cpu" "$(grep 'compose' "$LOG" | tail -1)" "compose down covers both hardware profiles"
out=$(run uninstall.sh --purge-everything --yes)
t_not "purge-everything deletes it all" test -e "$VIRELO_DATA_DIR"
t_done
