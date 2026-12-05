#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Restore Virelo from a restic snapshot made by backup.sh. This REPLACES the current databases,
# configuration, secrets and object storage.
#
#   sudo ./restore.sh --list
#   sudo ./restore.sh latest                 # the newest backup made on THIS machine
#   sudo ./restore.sh latest --host old-srv  # the newest backup made on another machine (see --list)
#   sudo ./restore.sh 1a2b3c4d [--yes]
#   sudo ./restore.sh --offsite --list       # the same, from the off-site copy (backup.sh --offsite-setup)
#   sudo ./restore.sh --offsite latest       # e.g. on a new machine after losing the old one
#
# Works on the machine the backup came from and on a fresh one (install.sh first, then restore): the
# database roles are re-keyed to the restored passwords, and settings that describe this machine's
# hardware are kept from the current installation.
source "$(dirname "$0")/infrastructure/install/lib.sh"
source "$(dirname "$0")/infrastructure/install/offsite.sh"

usage() { echo "usage: sudo ./restore.sh [--offsite] <snapshot-id|latest [--host NAME]> [--yes]   (list snapshots: --list)"; }
ARGS=("$@")
SNAP=""; YES=0; LIST=0; OFFSITE=0; FROM_HOST=""
while [[ $# -gt 0 ]]; do
  case $1 in
    -y|--yes) YES=1; shift ;;
    --list) LIST=1; shift ;;
    --offsite) OFFSITE=1; shift ;;
    --host) FROM_HOST=$(opt_value "$@"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) usage >&2; fail "unknown option: $1" ;;
    *) [[ -z $SNAP ]] || { usage >&2; fail "only one snapshot, please (got $SNAP and $1)"; }; SNAP=$1; shift ;;
  esac
done
require_root "${ARGS[@]}"
[[ -z $FROM_HOST || $SNAP == latest || $LIST == 1 ]] || fail "--host only applies to 'latest' (a snapshot id is already unique)"

REPO=$VIRELO_DATA_DIR/backups/restic
PASSFILE=$VIRELO_SECRETS_DIR/restic.password
export RESTIC_REPOSITORY=$REPO RESTIC_PASSWORD_FILE=$PASSFILE
have restic || fail "restic is not installed (sudo apt install restic)"
if (( OFFSITE )); then
  # Restore from the off-site repository: put your saved backup-offsite.env and restic-offsite.password in
  # the secrets directory first (root, mode 600).
  offsite_configured || fail "$OFFSITE_ENV missing: put your saved copy there (root, mode 600), and $OFFSITE_PASSFILE too"
  restic() { offsite_restic "$@"; }
else
  [[ -s $PASSFILE ]] || fail "backup password $PASSFILE missing: put your saved copy there (mode 600)"
fi

(( LIST )) && { restic snapshots --tag virelo ${FROM_HOST:+--host "$FROM_HOST"}; exit 0; }
[[ -n $SNAP ]] || { usage >&2; fail "no snapshot given"; }
[[ -r $VIRELO_ENV_FILE ]] || fail "$VIRELO_ENV_FILE missing: on a new machine, run sudo ./install.sh first, then restore"

# `latest` is the newest snapshot made on this machine (a repository can hold several machines' backups, for
# example a shared off-site one); --host picks another machine's. Never silently another machine's data.
if [[ $SNAP == latest ]]; then
  host=${FROM_HOST:-$(hostname)}
  json=$(restic snapshots --tag virelo --json) || fail "could not list the snapshots"
  SNAP=$(jq -r --arg h "$host" '[.[] | select(.hostname == $h)] | sort_by(.time) | last | .short_id // .id // empty' <<<"$json")
  if [[ -z $SNAP ]]; then
    hosts=$(jq -r '[.[].hostname] | unique | join(", ")' <<<"$json")
    [[ -n $hosts ]] || fail "there are no snapshots in this repository"
    fail "no snapshot from host '$host'. Snapshots exist from: $hosts. Choose one with: sudo ./restore.sh latest --host NAME"
  fi
  info "latest snapshot from $host: $SNAP"
fi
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
[[ -f $SRC/config/virelo.env ]] || fail "snapshot has no config/virelo.env"

# Settings that describe this machine rather than the data: keep the current ones. (A snapshot from a GPU
# server restored on a CPU machine must not switch it to GPU mode.)
# The image version (VIRELO_IMAGE_TAG) is kept too: it must match the code checked out here. To go back to
# an older release, check out its code and run install.sh --use-release <old> --skip-stack before restoring.
# VIRELO_DOCKER_GID: the docker socket's group differs between machines (recovery-proxy needs this one).
# Not VIRELO_LLM_GPU_MEMORY_AUTO: it travels with llm.env (restored below), so the next install.sh/update.sh
# still sees the value as automatic and recomputes it for this machine's GPU.
HOST_KEYS=(VIRELO_DATA_DIR VIRELO_HTTP_PORT VIRELO_CPU_ONLY VIRELO_PROFILES VIRELO_GPU_COUNT VIRELO_MEDIA_GPU
  VIRELO_MEDIA_GPU_AUTO TEI_GPU_VERSION TEI_GPU_VERSION_AUTO TEI_CPU_VERSION TEI_CPU_VERSION_AUTO
  COMFYUI_RESERVE_VRAM COMFYUI_RESERVE_VRAM_AUTO VIRELO_MEDIA_MODELS VIRELO_DOCKER_GID)
declare -A HOST=()
for k in "${HOST_KEYS[@]}"; do HOST[$k]=$(env_get "$k"); done
OLD_PROFILES=$(env_get VIRELO_PROFILES)
LLM_AUTO=$(env_get VIRELO_LLM_GPU_MEMORY_AUTO)
IMAGE_TAG=$(env_get VIRELO_IMAGE_TAG); IMAGE_REGISTRY=$(env_get VIRELO_IMAGE_REGISTRY)
cp -a "$VIRELO_DATA_DIR/config/llm.env" "$WORK/llm.env.current" 2>/dev/null || true

step "Stopping application services"
compose stop web admin api worker temporal-ui temporal grafana seaweedfs >/dev/null

step "Restoring files"
rsync -a --delete "$SRC/config/" "$VIRELO_DATA_DIR/config/"
# The backup passwords and off-site settings are not in snapshots: keep this machine's.
rsync -a --delete --exclude restic.password --exclude backup-offsite.env --exclude restic-offsite.password \
  "$SRC/secrets/" "$VIRELO_SECRETS_DIR/"
rsync -a --delete "$SRC/objects/" "$VIRELO_DATA_DIR/objects/"
[[ -d $SRC/data/grafana ]] && rsync -a --delete "$SRC/data/grafana/" "$VIRELO_DATA_DIR/data/grafana/"
for k in "${HOST_KEYS[@]}"; do [[ -z ${HOST[$k]} ]] || env_set "$k" "${HOST[$k]}"; done
env_set VIRELO_IMAGE_TAG "$IMAGE_TAG"; [[ -z $IMAGE_REGISTRY ]] || env_set VIRELO_IMAGE_REGISTRY "$IMAGE_REGISTRY"
if [[ $(kv_get "$SRC/config/virelo.env" VIRELO_PROFILES) != "$OLD_PROFILES" && -f $WORK/llm.env.current ]]; then
  # The snapshot's language model is for the other mode; keep this machine's.
  cp "$VIRELO_DATA_DIR/config/llm.env" "$VIRELO_DATA_DIR/config/llm.env.from-backup"
  cp "$WORK/llm.env.current" "$VIRELO_DATA_DIR/config/llm.env"
  [[ -z $LLM_AUTO ]] || env_set VIRELO_LLM_GPU_MEMORY_AUTO "$LLM_AUTO"   # it goes with this llm.env
  warn "The backup is from a $(kv_get "$SRC/config/virelo.env" VIRELO_PROFILES) installation; kept this machine's llm.env (the backup's is llm.env.from-backup)"
fi
chown root:docker "$VIRELO_ENV_FILE"; chmod 640 "$VIRELO_ENV_FILE"
chown root:10001 "$VIRELO_SECRETS_DIR"; chmod 750 "$VIRELO_SECRETS_DIR"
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

# Role passwords live in the database cluster, not in the dumps. On a fresh machine the cluster was created
# with that install's passwords, while virelo.env now holds the backup's: set the roles to match, or the
# migrate job, Temporal and the API cannot log in. (The local socket inside the container needs no password.)
# Passwords go through stdin, never the command line.
sql_literal() { local v=${1//\'/\'\'}; printf "'%s'" "$v"; }
{
  printf 'ALTER ROLE virelo WITH PASSWORD %s;\n' "$(sql_literal "$(env_get POSTGRES_PASSWORD)")"
  printf 'ALTER ROLE virelo_app WITH LOGIN NOBYPASSRLS PASSWORD %s;\n' "$(sql_literal "$(env_get VIRELO_DB_APP_PASSWORD)")"
} | compose exec -T postgres psql -U virelo -d postgres -q -v ON_ERROR_STOP=1 >/dev/null \
  || fail "could not set the database role passwords"
ok "database roles match the restored virelo.env"

step "Starting Virelo"
"$VIRELO_ROOT/infrastructure/install/stack.sh" up
ok "Restored snapshot $SNAP. Check with ./doctor.sh"
