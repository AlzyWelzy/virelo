#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Encrypted, deduplicated local backups with restic.
#
#   sudo ./backup.sh                  # back up now
#   sudo ./backup.sh --list           # list snapshots
#   sudo ./backup.sh --verify         # restore the latest snapshot into a throwaway database and check it
#   sudo ./backup.sh --install-timer  # back up daily at ~03:30 (systemd timer)
#   sudo ./backup.sh --remove-timer
#
# What is backed up: all databases (consistent pg_dump), configuration, secrets (incl. the master
# encryption key) and object storage. Not backed up: model weights (re-downloadable), metrics and logs.
#
# Backups live on this machine under $VIRELO_DATA_DIR/backups/restic. They protect against mistakes and
# bad updates, NOT against losing the disk: copy that directory and the restic password elsewhere.
source "$(dirname "$0")/infrastructure/install/lib.sh"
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
  install -m 644 /dev/stdin /etc/systemd/system/virelo-backup.service <<UNIT
[Unit]
Description=Virelo backup
After=virelo.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=$VIRELO_ROOT/backup.sh
Nice=10
IOSchedulingClass=idle
UNIT
  install -m 644 /dev/stdin /etc/systemd/system/virelo-backup.timer <<UNIT
[Unit]
Description=Daily Virelo backup

[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now virelo-backup.timer >/dev/null
  ok "Daily backup enabled: systemctl list-timers virelo-backup.timer"
}

verify_latest() {
  ensure_restic
  local img counts live
  VERIFY_WORK=$(mktemp -d "$VIRELO_DATA_DIR/backups/verify.XXXXXX"); chmod 700 "$VERIFY_WORK"
  VERIFY_PG="virelo-restore-verify-$$"
  img=$(compose config --images 2>/dev/null | grep -m1 pgvector)
  trap 'docker rm -f "$VERIFY_PG" >/dev/null 2>&1; rm -rf "$VERIFY_WORK"' EXIT
  local work=$VERIFY_WORK pg=$VERIFY_PG
  step "Verifying the latest snapshot"
  restic restore -q latest --tag virelo --target "$work" --include "$STAGING"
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

case ${1:-} in
  --verify) verify_latest; exit 0 ;;
  --list) ensure_restic; restic snapshots; exit 0 ;;
  --install-timer) install_timer; exit 0 ;;
  --remove-timer) systemctl disable --now virelo-backup.timer 2>/dev/null || true
                  rm -f /etc/systemd/system/virelo-backup.{service,timer}; systemctl daemon-reload; ok "Timer removed"; exit 0 ;;
  "") ;;
  *) fail "unknown option: $1 (see the header of $0)" ;;
esac

ensure_restic
step "Dumping databases"
rm -rf "$STAGING"; mkdir -p "$STAGING"; chmod 700 "$STAGING"
trap 'rm -rf "$STAGING"' EXIT
for db in "${DATABASES[@]}"; do
  compose exec -T postgres pg_dump -U virelo -d "$db" -Fc --no-owner >"$STAGING/$db.dump" \
    || fail "pg_dump of $db failed (is the stack running? ./doctor.sh)"
  ok "$db ($(du -h "$STAGING/$db.dump" | cut -f1))"
done
cat >"$STAGING/manifest.json" <<JSON
{"virelo_version": "$(git -C "$VIRELO_ROOT" describe --always --dirty 2>/dev/null || echo unknown)",
 "created_at": "$(date -u +%FT%TZ)", "databases": ["${DATABASES[*]// /\", \"}"]}
JSON

step "Writing snapshot"
paths=("$STAGING" "$VIRELO_DATA_DIR/config" "$VIRELO_SECRETS_DIR" "$VIRELO_DATA_DIR/objects")
[[ -d $VIRELO_DATA_DIR/data/grafana ]] && paths+=("$VIRELO_DATA_DIR/data/grafana")
restic backup -q --tag virelo --exclude "$PASSFILE" "${paths[@]}"
restic forget -q --tag virelo --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
restic check -q >/dev/null || warn "restic check reported problems: restic -r $REPO check"
touch "$VIRELO_DATA_DIR/backups/last-success"
# The id of this snapshot, for update.sh's rollback instructions.
restic snapshots -q --tag virelo --json | jq -r 'sort_by(.time) | last | .short_id // empty' \
  >"$VIRELO_DATA_DIR/backups/last-snapshot" || true
ok "Backup complete: $(restic snapshots --tag virelo --latest 1 --compact | sed -n 3p | awk '{print $1, $2, $3}')"
info "Repository: $REPO ($(du -sh "$REPO" | cut -f1)). Copy it and $PASSFILE off this machine for disaster recovery."
