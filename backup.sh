#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Encrypted, deduplicated local backups with restic.
#
#   sudo ./backup.sh                  # back up now
#   sudo ./backup.sh --list           # list snapshots
#   sudo ./backup.sh --verify         # restore the latest snapshot into a throwaway database and check it
#   sudo ./backup.sh --verify-pitr    # replay the latest base backup and all archived WAL into a throwaway one
#   sudo ./backup.sh --pitr-list      # base backups and archived WAL for point-in-time recovery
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
# Point-in-time recovery: every run also takes a PostgreSQL base backup into $VIRELO_DATA_DIR/backups/pitr,
# where the database archives its changes (WAL) continuously, at least every 5 minutes. The databases can then
# be restored to any moment of the last VIRELO_PITR_KEEP_DAYS days (default 3): sudo ./restore.sh --pitr TIME.
# This copy stays on this machine (it is not in the snapshots). VIRELO_PITR=false in virelo.env turns it off.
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
PITR_DIR=$VIRELO_DATA_DIR/backups/pitr
DATABASES=(virelo temporal temporal_visibility)
export RESTIC_REPOSITORY=$REPO RESTIC_PASSWORD_FILE=$PASSFILE

ensure_restic() {
  have restic || { step "Installing restic"; apt_get update -q >/dev/null; apt_install restic; }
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

pitr_on() { [[ -e $PITR_DIR/enabled ]]; }
pitr() { compose exec -T -u postgres postgres virelo-pitr "$@"; }

# After each backup: a base backup for point-in-time recovery, and what is no longer needed is pruned.
pitr_backup() {
  local days b
  if [[ $(env_get VIRELO_PITR) == false ]]; then
    if pitr_on; then pitr disable && ok "Point-in-time recovery turned off (VIRELO_PITR=false); its archive was removed"; fi
    return 0
  fi
  days=$(env_get VIRELO_PITR_KEEP_DAYS); days=${days:-3}
  [[ $days =~ ^[0-9]+$ ]] || { warn "VIRELO_PITR_KEEP_DAYS must be a whole number of days, not '$days'; using 3"; days=3; }
  step "Base backup for point-in-time recovery"
  pitr enable || return 1
  b=$(pitr base 2>/dev/null) || return 1
  pitr prune "$days" >/dev/null || return 1
  ok "base backup $b ($(du -sh "$PITR_DIR/base/$b" | cut -f1)); WAL archive $(du -sh "$PITR_DIR/wal" | cut -f1)"
  info "The databases can be restored to any moment of the last $days days: sudo ./restore.sh --pitr-list"
}

# Make the archive include everything committed so far (the current WAL file is archived when it is full,
# or after archive_timeout). Waits up to a minute.
pitr_flush() {
  compose exec -T postgres psql -U virelo -d postgres -XqAtc "select pg_switch_wal()" >/dev/null || return 1
  local _
  for _ in $(seq 1 60); do
    [[ $(compose exec -T postgres psql -U virelo -d postgres -XAtc \
      "select coalesce(last_archived_wal >= pg_walfile_name(pg_current_wal_lsn() - 1), false) from pg_stat_archiver") == t ]] && return 0
    sleep 1
  done
  return 1
}

# Replay the newest base backup and every archived WAL file into a throwaway database and compare it with
# the live one: proves that point-in-time recovery would work today.
verify_pitr() {
  pitr_on || fail "point-in-time recovery is not enabled yet; it starts with the next sudo ./backup.sh"
  local img base counts live state _
  img=$(compose config --images 2>/dev/null | grep -m1 pgvector)
  step "Verifying point-in-time recovery (base backup + archived WAL)"
  pitr_flush || warn "the newest changes were not archived within a minute; checking with what is there"
  base=$(pitr pick "$(date -u +%s)") || fail "no base backup yet: sudo ./backup.sh"
  PITR_VOL="virelo-pitr-verify-$$"; PITR_PG="virelo-pitr-verify-$$"
  trap 'docker rm -f "$PITR_PG" >/dev/null 2>&1; docker volume rm "$PITR_VOL" >/dev/null 2>&1' EXIT
  docker volume create "$PITR_VOL" >/dev/null
  docker run --rm --network none -v "$PITR_VOL:/var/lib/postgresql" -v "$PITR_DIR:/pitr:ro" \
    -v "$VIRELO_ROOT/infrastructure/postgres/pitr.sh:/usr/local/bin/virelo-pitr:ro" \
    --entrypoint virelo-pitr "$img" prepare "$base" end >/dev/null
  docker run -d --name "$PITR_PG" --network none -e POSTGRES_USER=virelo -e POSTGRES_PASSWORD=verify \
    -v "$PITR_VOL:/var/lib/postgresql" -v "$PITR_DIR:/pitr:ro" "$img" \
    postgres -c archive_mode=off -c hot_standby=off >/dev/null  # no hot standby: no need to match max_connections
  for _ in $(seq 1 1800); do
    state=$(docker exec "$PITR_PG" psql -U virelo -d postgres -XAtc "select pg_is_in_recovery()" 2>/dev/null || true)
    [[ $state == f ]] && break
    [[ $(docker inspect -f '{{.State.Running}}' "$PITR_PG") == true ]] \
      || { docker logs --tail 20 "$PITR_PG" >&2; fail "replaying the archived WAL failed"; }
    sleep 1
  done
  [[ $state == f ]] || fail "replaying the archived WAL did not finish within 30 minutes"
  counts=$(docker exec "$PITR_PG" psql -U virelo -d virelo -Atc \
    "select (select count(*) from users)||' users, '||(select count(*) from conversations)||' conversations, '||(select count(*) from messages)||' messages'")
  live=$(compose exec -T postgres psql -U virelo -d virelo -Atc \
    "select (select count(*) from users)||' users, '||(select count(*) from conversations)||' conversations, '||(select count(*) from messages)||' messages'")
  ok "base backup $base + archived WAL replay cleanly: $counts (live now: $live)"
}

# The weekly restore test: the local snapshot, then the off-site one if configured, then point-in-time
# recovery if enabled. Records success.
verify_scheduled() {
  ( verify_latest ) || fail "restore test of the latest local snapshot FAILED"
  if pitr_on; then
    ( verify_pitr ) || fail "point-in-time recovery test FAILED"
  fi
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
  --verify-pitr) verify_pitr; exit 0 ;;
  --pitr-list) pitr_on || fail "point-in-time recovery is not enabled yet; it starts with the next sudo ./backup.sh"
               pitr list; exit 0 ;;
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
tags=(--tag virelo)
# update.sh's rollback point: tagged so a second backup the same day cannot prune it (the daily rule keeps one
# snapshot per day). The last 3 rollback points are kept whatever their age.
[[ ${VIRELO_BACKUP_PRE_UPDATE:-0} == 1 ]] && tags+=(--tag pre-update)
restic backup -q "${tags[@]}" "${excludes[@]}" "${paths[@]}"
restic forget -q --tag virelo --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --keep-tag pre-update --prune
restic forget -q --tag pre-update --keep-last 3 --prune
restic check -q >/dev/null || warn "restic check reported problems: restic -r $REPO check"
touch "$VIRELO_DATA_DIR/backups/last-success"
pitr_failed=0
pitr_backup || { pitr_failed=1; warn "The base backup for point-in-time recovery FAILED (the snapshot is fine); it is retried on the next run"; }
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
(( ! pitr_failed )) || exit 4
