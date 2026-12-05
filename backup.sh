#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Encrypted, deduplicated local backups with restic.
#
#   sudo ./backup.sh                  # back up now
#   sudo ./backup.sh --list           # list snapshots
#   sudo ./backup.sh --verify         # restore the latest snapshot into a throwaway database and check it
#   sudo ./backup.sh --install-timer  # back up daily at ~03:30, test-restore weekly (systemd timers)
#   sudo ./backup.sh --remove-timer
#   sudo ./backup.sh --offsite-setup <repo>  # also copy every snapshot to an off-site restic repository
#   sudo ./backup.sh --offsite-list   # list off-site snapshots
#   sudo ./backup.sh --verify --offsite      # check the latest OFF-SITE snapshot restores cleanly
#   sudo ./backup.sh --offsite-remove [--yes]  # stop copying off-site (the remote repository is left untouched)
#   ./backup.sh --help
#
# What is backed up: all databases (consistent pg_dump), configuration, secrets (incl. the master
# encryption key) and object storage. Not backed up: model weights (re-downloadable), metrics and logs.
#
# Backups live on this machine under $VIRELO_DATA_DIR/backups/restic. On their own they protect against
# mistakes and bad updates, NOT against losing the disk. With --offsite-setup, every backup run also copies its
# snapshots to a second repository elsewhere (SFTP, S3-compatible, B2, REST server, rclone); see
# infrastructure/install/offsite.sh and docs/BACKUP_AND_RESTORE.md.
source "$(dirname "$0")/infrastructure/install/lib.sh"
source "$(dirname "$0")/infrastructure/install/offsite.sh"

usage() { awk 'NR > 2 && /^#/ { sub(/^# ?/, ""); print; next } NR > 2 { exit }' "$0"; }
case ${1:-} in -h|--help) usage; exit 0 ;; esac
require_root "$@"

REPO=$VIRELO_DATA_DIR/backups/restic
PASSFILE=$VIRELO_SECRETS_DIR/restic.password
STAGING=$VIRELO_DATA_DIR/backups/staging
DATABASES=(virelo temporal temporal_visibility)
export RESTIC_REPOSITORY=$REPO RESTIC_PASSWORD_FILE=$PASSFILE

ensure_restic() {
  have restic || { step "Installing restic"; apt-get update -q >/dev/null; apt_install restic; }
  if [[ ! -s $PASSFILE ]]; then
    random_secret 48 64 >"$PASSFILE"; chmod 600 "$PASSFILE"; chown root:root "$PASSFILE"
    ok "Generated backup password: $PASSFILE (keep a copy somewhere safe, off this machine)"
  fi
  if [[ ! -f $REPO/config ]]; then
    mkdir -p "$REPO"; chmod 700 "$REPO"
    restic init -q && ok "Created backup repository $REPO"
  fi
}

install_timer() {
  write_file 644 /etc/systemd/system/virelo-backup.service <<UNIT
[Unit]
Description=Virelo backup
After=virelo.service
Requires=docker.service

[Service]
Type=oneshot
Environment="VIRELO_DATA_DIR=$VIRELO_DATA_DIR"
ExecStart=$VIRELO_ROOT/backup.sh
Nice=10
IOSchedulingClass=idle
UNIT
  write_file 644 /etc/systemd/system/virelo-backup.timer <<UNIT
[Unit]
Description=Daily Virelo backup

[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  # Weekly restore test (decision D-40): restore the latest snapshot into a throwaway database and compare,
  # and the same from the off-site copy when one is configured.
  write_file 644 /etc/systemd/system/virelo-backup-verify.service <<UNIT
[Unit]
Description=Virelo weekly restore test
After=virelo.service
Requires=docker.service

[Service]
Type=oneshot
Environment="VIRELO_DATA_DIR=$VIRELO_DATA_DIR"
ExecStart=$VIRELO_ROOT/backup.sh --verify-scheduled
Nice=10
IOSchedulingClass=idle
UNIT
  write_file 644 /etc/systemd/system/virelo-backup-verify.timer <<UNIT
[Unit]
Description=Weekly Virelo restore test

[Timer]
OnCalendar=Sun *-*-* 05:00:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now virelo-backup.timer virelo-backup-verify.timer >/dev/null
  ok "Daily backup and weekly restore test enabled: systemctl list-timers 'virelo-backup*'"
}

# The weekly restore test: the local snapshot, then the off-site one if configured. Records success.
verify_scheduled() {
  ( verify_latest ) || fail "restore test of the latest local snapshot FAILED"
  if offsite_configured; then
    ( verify_latest offsite ) || fail "restore test of the latest off-site snapshot FAILED"
  fi
  touch "$VIRELO_DATA_DIR/backups/last-verify-success"
  ok "Restore test passed"
}

verify_latest() { # verify_latest [offsite]
  ensure_restic
  local img counts live run=restic where="latest snapshot"
  if [[ ${1:-} == offsite ]]; then
    offsite_configured || fail "no off-site repository configured (sudo ./backup.sh --offsite-setup <repo>)"
    run=offsite_restic; where="latest OFF-SITE snapshot"
  fi
  VERIFY_WORK=$(mktemp -d "$VIRELO_DATA_DIR/backups/verify.XXXXXX"); chmod 700 "$VERIFY_WORK"
  VERIFY_PG="virelo-restore-verify-$$"
  img=$(compose config --images 2>/dev/null | grep -m1 pgvector)
  trap 'docker rm -f "$VERIFY_PG" >/dev/null 2>&1; rm -rf "$VERIFY_WORK"' EXIT
  local work=$VERIFY_WORK pg=$VERIFY_PG
  step "Verifying the $where"
  # This machine's newest snapshot (an off-site repository may hold other machines' too).
  "$run" restore -q latest --tag virelo --host "$(hostname)" --target "$work" --include "$STAGING"
  docker run -d --name "$pg" --network none -e POSTGRES_USER=virelo -e POSTGRES_PASSWORD=verify \
    -v "$work$STAGING:/dumps:ro" "$img" >/dev/null
  for _ in $(seq 1 60); do docker exec "$pg" pg_isready -U virelo -q 2>/dev/null && break; sleep 1; done
  sleep 2
  # Same roles the init script creates on a real install; grants in the dump refer to them.
  docker exec "$pg" psql -U virelo -d postgres -qc "CREATE ROLE virelo_app NOLOGIN NOBYPASSRLS" >/dev/null
  for db in "${DATABASES[@]}"; do
    docker exec "$pg" createdb -U virelo "$db" 2>/dev/null || true
    docker exec "$pg" pg_restore -U virelo -d "$db" --no-owner --exit-on-error "/dumps/$db.dump" \
      || fail "restoring $db from the snapshot failed"
  done
  counts=$(docker exec "$pg" psql -U virelo -d virelo -Atc \
    "select (select count(*) from users)||' users, '||(select count(*) from conversations)||' conversations, '||(select count(*) from messages)||' messages'")
  live=$(compose exec -T postgres psql -U virelo -d virelo -Atc \
    "select (select count(*) from users)||' users, '||(select count(*) from conversations)||' conversations, '||(select count(*) from messages)||' messages'")
  ok "snapshot restores cleanly: $counts (live now: $live)"
}

# Stopping the off-site copy removes its settings (credentials included): with nothing else, the next machine
# loss is unrecoverable, so ask first.
offsite_remove() { # offsite_remove [--yes]
  [[ -z ${1:-} || $1 == --yes || $1 == -y ]] || fail "unknown option: $1 (usage: sudo ./backup.sh --offsite-remove [--yes])"
  if [[ -z ${1:-} ]]; then
    [[ -t 0 ]] || fail "--offsite-remove asks for confirmation; add --yes to run it without a terminal"
    warn "Backups will no longer be copied off this machine; its off-site settings ($OFFSITE_ENV) are deleted."
    read -r -p "Type REMOVE to continue: " answer
    [[ $answer == REMOVE ]] || fail "aborted"
  fi
  rm -f "$OFFSITE_ENV" "$OFFSITE_STAMP"
  ok "Off-site copying stopped. The remote repository and $OFFSITE_PASSFILE were left as they are."
}

case ${1:-} in
  --verify) if [[ ${2:-} == --offsite ]]; then verify_latest offsite; else verify_latest; fi; exit 0 ;;
  --verify-scheduled) verify_scheduled; exit 0 ;;
  --list) ensure_restic; restic snapshots; exit 0 ;;
  --offsite-setup) ensure_restic; offsite_setup "${2:-}" "$REPO" "$PASSFILE"
                   info "The next backup copies all snapshots; to do it now: sudo ./backup.sh"; exit 0 ;;
  --offsite-list) offsite_configured || fail "no off-site repository configured"; offsite_restic snapshots --tag virelo; exit 0 ;;
  --offsite-remove) offsite_remove "${2:-}"; exit 0 ;;
  --install-timer) install_timer; exit 0 ;;
  --remove-timer) systemctl disable --now virelo-backup.timer virelo-backup-verify.timer 2>/dev/null || true
                  rm -f /etc/systemd/system/virelo-backup{,-verify}.{service,timer}; systemctl daemon-reload; ok "Timers removed"; exit 0 ;;
  "") ;;
  *) fail "unknown option: $1 (see the header of $0)" ;;
esac

ensure_restic
# One backup at a time: the timer's run and an update's would delete each other's dumps in $STAGING.
mkdir -p "$VIRELO_DATA_DIR/backups"
exec 9>"$VIRELO_DATA_DIR/backups/.lock"
flock -n 9 || fail "another backup is running; try again when it has finished"
step "Dumping databases"
rm -rf "$STAGING"; mkdir -p "$STAGING"; chmod 700 "$STAGING"
trap 'rm -rf "$STAGING"' EXIT
for db in "${DATABASES[@]}"; do
  compose exec -T postgres pg_dump -U virelo -d "$db" -Fc --no-owner >"$STAGING/$db.dump" \
    || fail "pg_dump of $db failed (is the stack running? ./doctor.sh)"
  ok "$db ($(du -h "$STAGING/$db.dump" | cut -f1))"
done
jq -n --arg v "$(virelo_version)" \
  --arg t "$(date -u +%FT%TZ)" '{virelo_version: $v, created_at: $t, databases: $ARGS.positional}' \
  --args "${DATABASES[@]}" >"$STAGING/manifest.json"

step "Writing snapshot"
paths=("$STAGING" "$VIRELO_DATA_DIR/config" "$VIRELO_SECRETS_DIR" "$VIRELO_DATA_DIR/objects")
[[ -d $VIRELO_DATA_DIR/data/grafana ]] && paths+=("$VIRELO_DATA_DIR/data/grafana")
excludes=(--exclude "$PASSFILE")
for f in "${OFFSITE_FILES[@]}"; do excludes+=(--exclude "$VIRELO_SECRETS_DIR/$f"); done
restic backup -q --tag virelo "${excludes[@]}" "${paths[@]}"
restic forget -q --tag virelo --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
restic check -q >/dev/null || warn "restic check reported problems: restic -r $REPO check"
touch "$VIRELO_DATA_DIR/backups/last-success"
# The id of this snapshot, for update.sh's rollback instructions.
restic snapshots -q --tag virelo --json | jq -r 'sort_by(.time) | last | .short_id // empty' \
  >"$VIRELO_DATA_DIR/backups/last-snapshot" || true
ok "Backup complete: $(restic snapshots --tag virelo --latest 1 --compact | sed -n 3p | awk '{print $1, $2, $3}')"
if offsite_configured; then
  if ! offsite_copy "$REPO" "$PASSFILE"; then
    warn "The local backup succeeded but the off-site copy FAILED; it is retried on the next run."
    exit 3 # the timer unit shows as failed, so it gets noticed
  fi
else
  info "Repository: $REPO ($(du -sh "$REPO" | cut -f1)). It is on this machine only: set up an off-site copy"
  info "with sudo ./backup.sh --offsite-setup <repo>, or copy it and $PASSFILE elsewhere yourself."
fi
