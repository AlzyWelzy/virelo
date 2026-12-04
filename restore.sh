#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Restore Virelo from a restic snapshot made by backup.sh. This REPLACES the current databases,
# configuration, secrets and object storage.
#
#   sudo ./restore.sh --list
#   sudo ./restore.sh latest
#   sudo ./restore.sh 1a2b3c4d [--yes]
source "$(dirname "$0")/infrastructure/install/lib.sh"
require_root "$@"

REPO=$VIRELO_DATA_DIR/backups/restic
PASSFILE=$VIRELO_SECRETS_DIR/restic.password
export RESTIC_REPOSITORY=$REPO RESTIC_PASSWORD_FILE=$PASSFILE
have restic || fail "restic is not installed (sudo apt install restic)"
[[ -s $PASSFILE ]] || fail "backup password $PASSFILE missing: put your saved copy there (mode 600)"

SNAP=${1:-}; YES=0; [[ ${2:-} == --yes || ${2:-} == -y ]] && YES=1
[[ $SNAP == --list ]] && { restic snapshots --tag virelo; exit 0; }
[[ -n $SNAP ]] || fail "usage: sudo ./restore.sh <snapshot-id|latest> [--yes]   (list: --list)"
restic snapshots --tag virelo "$SNAP" >/dev/null 2>&1 || fail "snapshot $SNAP not found"

if (( ! YES )); then
  warn "This replaces ALL current Virelo data with snapshot $SNAP. Data written since then is lost."
  read -r -p "Type RESTORE to continue: " answer
  [[ $answer == RESTORE ]] || fail "aborted"
fi

WORK=$(mktemp -d "$VIRELO_DATA_DIR/backups/restore.XXXXXX"); chmod 700 "$WORK"
trap 'rm -rf "$WORK"' EXIT
step "Extracting snapshot $SNAP"
restic restore -q "$SNAP" --target "$WORK"
SRC=$WORK$VIRELO_DATA_DIR
[[ -d $SRC/backups/staging ]] || fail "snapshot has no database dumps"

step "Stopping application services"
compose stop web admin api worker temporal-ui temporal grafana seaweedfs >/dev/null

step "Restoring files"
rsync -a --delete "$SRC/config/" "$VIRELO_DATA_DIR/config/"
rsync -a --delete --exclude restic.password "$SRC/secrets/" "$VIRELO_SECRETS_DIR/"
rsync -a --delete "$SRC/objects/" "$VIRELO_DATA_DIR/objects/"
[[ -d $SRC/data/grafana ]] && rsync -a --delete "$SRC/data/grafana/" "$VIRELO_DATA_DIR/data/grafana/"
ok "config, secrets, objects"

step "Restoring databases"
compose up -d --wait postgres >/dev/null
for dump in "$SRC"/backups/staging/*.dump; do
  db=$(basename "$dump" .dump)
  compose exec -T postgres psql -U virelo -d postgres -q -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" -c "CREATE DATABASE \"$db\" OWNER virelo" >/dev/null
  compose exec -T postgres pg_restore -U virelo -d "$db" --no-owner --exit-on-error <"$dump" \
    || fail "restoring $db failed"
  ok "$db"
done
# Extensions, grants and the app role's password are re-applied by the migrate job on start.

step "Starting Virelo"
"$VIRELO_ROOT/infrastructure/install/stack.sh" up
ok "Restored snapshot $SNAP. Check with ./doctor.sh"
