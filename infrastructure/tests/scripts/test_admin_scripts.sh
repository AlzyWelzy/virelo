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
SNAPS=$T_TMP/snapshots.json; echo '[]' >"$SNAPS"
t_stub restic 'echo "restic $*" >>'"$LOG"'; [[ $1 == snapshots && $* == *missing* ]] && exit 1
[[ $1 == snapshots && $* == *--json* ]] && cat '"$SNAPS"'; exit 0'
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

# restore.sh --pitr: refused until backup.sh enabled it; then times are checked before anything stops
out=$(run restore.sh --pitr "2026-12-05 14:04 UTC"); t_contains "point-in-time recovery is not enabled" "$out" "--pitr needs it enabled"
out=$(run restore.sh --pitr); t_contains "--pitr needs a value" "$out" "--pitr without a time"
mkdir -p "$VIRELO_DATA_DIR/backups/pitr"; : >"$VIRELO_DATA_DIR/backups/pitr/enabled"
out=$(run restore.sh --pitr "not a time" --yes); t_contains "cannot read the time 'not a time'" "$out" "unreadable time refused"
out=$(run restore.sh --pitr "2099-01-01 00:00 UTC" --yes); t_contains "is in the future" "$out" "future time refused"
out=$(run restore.sh --pitr "2026-12-05 14:04 UTC" latest); t_contains "--pitr takes no snapshot" "$out" "--pitr with a snapshot refused"
: >"$LOG"; out=$(run restore.sh --pitr-list); t_contains "virelo-pitr list" "$(cat "$LOG")" "--pitr-list lists"
t_not "nothing stopped by --pitr-list or refused times" grep -q " stop " "$LOG"
rm -rf "$VIRELO_DATA_DIR/backups/pitr"

# restore.sh latest: the newest snapshot of THIS host; --host picks another; none here -> the hosts found
me=$(hostname)
cat >"$SNAPS" <<JSON
[{"short_id":"old1","hostname":"$me","time":"2026-01-01T00:00:00Z"},
 {"short_id":"new1","hostname":"$me","time":"2026-03-01T00:00:00Z"},
 {"short_id":"other9","hostname":"old-server","time":"2026-06-01T00:00:00Z"}]
JSON
out=$(run restore.sh latest --yes); t_contains "latest snapshot from $me: new1" "$out" "latest = newest of this host"
t_contains "restic restore -q new1" "$(cat "$LOG")" "restores this host's snapshot, not the newest overall"
out=$(run restore.sh --host old-server latest --yes); t_contains "latest snapshot from old-server: other9" "$out" "--host picks another host"
out=$(run restore.sh latest --host); t_contains "--host needs a value" "$out" "--host without a name"
out=$(run restore.sh new1 --host old-server); t_contains "--host only applies to 'latest'" "$out" "--host with an id refused"
echo '[{"short_id":"x1","hostname":"old-server","time":"2026-06-01T00:00:00Z"},{"short_id":"x2","hostname":"nas","time":"2026-06-02T00:00:00Z"}]' >"$SNAPS"
: >"$LOG"; out=$(run restore.sh latest --yes)
t_contains "no snapshot from host '$me'. Snapshots exist from: nas, old-server" "$out" "no snapshot of this host: hosts listed"
t_not "nothing restored without a snapshot of this host" grep -q "restic restore" "$LOG"
echo '[]' >"$SNAPS"; out=$(run restore.sh latest --yes); t_contains "no snapshots in this repository" "$out" "empty repository"

# --help works without root; backup.sh --offsite-remove asks first (or needs --yes without a terminal)
nobody() { setpriv --reuid=65534 --regid=65534 --clear-groups "$@"; }
# A copy the unprivileged user can read (a CI checkout under a private home directory is not readable).
PUB=$(mktemp -d); mkdir -p "$PUB/infrastructure/install"
cp "$ROOT/backup.sh" "$ROOT/restore.sh" "$PUB/"; cp "$ROOT"/infrastructure/install/*.sh "$PUB/infrastructure/install/"
chmod -R a+rX "$PUB"
out=$(cd / && nobody bash "$PUB/backup.sh" --help 2>&1); rc=$?
t_eq 0 "$rc" "backup.sh --help without root"; t_contains "--offsite-remove" "$out" "backup.sh --help shows the options"
out=$(cd / && nobody bash "$PUB/restore.sh" --help 2>&1); t_contains "usage:" "$out" "restore.sh --help without root"
out=$(cd / && nobody bash "$PUB/backup.sh" --list 2>&1); t_contains "run this with sudo" "$out" "backup.sh still needs root to work"
rm -rf "$PUB"
echo "VIRELO_OFFSITE_REPO=sftp:x:/y" >"$VIRELO_DATA_DIR/secrets/backup-offsite.env"
out=$(run backup.sh --offsite-remove </dev/null); t_contains "add --yes" "$out" "--offsite-remove without a terminal needs --yes"
t_ok "off-site settings kept" test -s "$VIRELO_DATA_DIR/secrets/backup-offsite.env"
out=$(run backup.sh --offsite-remove --force); t_contains "unknown option: --force" "$out" "--offsite-remove refuses other options"
out=$(run backup.sh --offsite-remove --yes); t_contains "Off-site copying stopped" "$out" "--offsite-remove --yes"
t_not "off-site settings removed" test -e "$VIRELO_DATA_DIR/secrets/backup-offsite.env"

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
