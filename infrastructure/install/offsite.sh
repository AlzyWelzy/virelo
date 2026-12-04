# shellcheck shell=bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Off-site backup copies: a second restic repository (SFTP, S3-compatible, Backblaze B2, a restic REST server,
# or anything rclone reaches) that receives a copy of every local snapshot. Sourced by backup.sh, restore.sh,
# doctor.sh and uninstall.sh after lib.sh.
#
# Configuration lives in the secrets directory and is never part of a snapshot (a snapshot must not hold the
# keys to its own off-site copy):
#   $VIRELO_SECRETS_DIR/backup-offsite.env      VIRELO_OFFSITE_REPO=<restic repository> plus the backend's
#                                               credentials (AWS_ACCESS_KEY_ID, B2_ACCOUNT_ID, ...), root 600
#   $VIRELO_SECRETS_DIR/restic-offsite.password the off-site repository's own password, root 600
# Keep copies of both files off this machine: they are what you need to restore after losing it.

OFFSITE_ENV=$VIRELO_SECRETS_DIR/backup-offsite.env
OFFSITE_PASSFILE=$VIRELO_SECRETS_DIR/restic-offsite.password
OFFSITE_STAMP=$VIRELO_DATA_DIR/backups/last-offsite-success
# shellcheck disable=SC2034  # used by backup.sh
OFFSITE_FILES=(backup-offsite.env restic-offsite.password) # excluded from snapshots and kept on restore
# Credentials restic reads from the environment, per backend. Only these keys are taken from the env file.
OFFSITE_KEYS='^(VIRELO_OFFSITE_REPO|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|AWS_DEFAULT_REGION|AWS_PROFILE|RESTIC_S3_STORAGE_CLASS|B2_ACCOUNT_ID|B2_ACCOUNT_KEY|AZURE_ACCOUNT_NAME|AZURE_ACCOUNT_KEY|AZURE_ACCOUNT_SAS|AZURE_ENDPOINT_SUFFIX|GOOGLE_PROJECT_ID|GOOGLE_APPLICATION_CREDENTIALS|RESTIC_REST_USERNAME|RESTIC_REST_PASSWORD|RCLONE_CONFIG|RCLONE_[A-Z0-9_]+)$'

offsite_configured() { [[ -s $OFFSITE_ENV ]] && [[ -n $(kv_get "$OFFSITE_ENV" VIRELO_OFFSITE_REPO) ]]; }

# The env file is read as data (KEY=VALUE lines, known keys only), never sourced, and must be root-owned and
# private: it holds cloud credentials.
offsite_check_files() {
  local f
  for f in "$OFFSITE_ENV" "$OFFSITE_PASSFILE"; do
    [[ -s $f ]] || fail "$f is missing (sudo ./backup.sh --offsite-setup <repository>)"
    [[ $(stat -c '%u %a' "$f") == "0 600" ]] || fail "$f must be owned by root with mode 600 (chown root:root, chmod 600)"
  done
}

# offsite_restic ARGS...: run restic against the off-site repository, in a subshell with its credentials.
offsite_restic() {
  offsite_check_files
  (
    local line key val
    while IFS= read -r line || [[ -n $line ]]; do
      [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
      key=${line%%=*}; val=${line#*=}
      [[ $key =~ $OFFSITE_KEYS ]] || { warn "ignoring unknown setting '$key' in $OFFSITE_ENV"; continue; }
      val=${val#\"}; val=${val%\"}; val=${val#\'}; val=${val%\'}
      export "$key=$val"
    done <"$OFFSITE_ENV"
    export RESTIC_REPOSITORY=$VIRELO_OFFSITE_REPO RESTIC_PASSWORD_FILE=$OFFSITE_PASSFILE
    unset RESTIC_PASSWORD
    command restic "$@" # `command`: restore.sh wraps `restic` in a function that calls this one
  )
}

# offsite_setup REPO: record the repository, create its password, initialise it (same chunker parameters as
# the local repository, so copies deduplicate), and say what to keep off this machine.
offsite_setup() {
  local repo=$1 local_repo=$2 local_pass=$3
  [[ -n $repo ]] || fail "usage: sudo ./backup.sh --offsite-setup <restic repository>   (see docs/BACKUP_AND_RESTORE.md)"
  [[ $repo == "$local_repo"* ]] && fail "the off-site repository must not be inside the local one"
  umask 077
  if [[ ! -s $OFFSITE_ENV ]]; then
    install -m 600 -o root -g root /dev/stdin "$OFFSITE_ENV" <<'ENV'
# Off-site backup repository for backup.sh (read as KEY=VALUE, never executed). Examples:
#   VIRELO_OFFSITE_REPO=sftp:backup@nas.example.org:/srv/backups/virelo
#   VIRELO_OFFSITE_REPO=s3:https://s3.eu-central-1.amazonaws.com/my-bucket/virelo
#   VIRELO_OFFSITE_REPO=b2:my-bucket:virelo
#   VIRELO_OFFSITE_REPO=rest:https://backup.example.org:8000/virelo
# Credentials for the backend go below (only restic's own variables are accepted), e.g.
#   AWS_ACCESS_KEY_ID=...        AWS_SECRET_ACCESS_KEY=...   (S3 and S3-compatible: MinIO, Garage, Wasabi, R2)
#   B2_ACCOUNT_ID=...            B2_ACCOUNT_KEY=...
#   RESTIC_REST_USERNAME=...     RESTIC_REST_PASSWORD=...
# SFTP uses root's SSH key and ~/.ssh/config; test it first with: sudo ssh backup@nas.example.org
ENV
  fi
  kv_set "$OFFSITE_ENV" VIRELO_OFFSITE_REPO "$repo"
  chown root:root "$OFFSITE_ENV"; chmod 600 "$OFFSITE_ENV"
  if [[ ! -s $OFFSITE_PASSFILE ]]; then
    random_secret 48 64 >"$OFFSITE_PASSFILE"; chown root:root "$OFFSITE_PASSFILE"; chmod 600 "$OFFSITE_PASSFILE"
    ok "Generated the off-site repository password: $OFFSITE_PASSFILE"
  fi
  if offsite_restic cat config >/dev/null 2>&1; then
    ok "Off-site repository already initialised: $repo"
  else
    offsite_restic init -q --from-repo "$local_repo" --from-password-file "$local_pass" --copy-chunker-params \
      || fail "could not initialise $repo. Add the backend's credentials to $OFFSITE_ENV and run this again."
    ok "Initialised off-site repository $repo"
  fi
  info "Keep copies of $OFFSITE_ENV and $OFFSITE_PASSFILE OFF this machine (a password manager is fine):"
  info "without them the off-site copy cannot be read. They are never included in snapshots."
}

# offsite_copy LOCAL_REPO LOCAL_PASSFILE: copy every local snapshot the off-site repository lacks, apply the
# same retention, check the repository's structure. Returns non-zero on failure (the local backup stands).
offsite_copy() {
  local local_repo=$1 local_pass=$2
  step "Copying snapshots off-site"
  offsite_restic copy -q --tag virelo --from-repo "$local_repo" --from-password-file "$local_pass" || return 1
  offsite_restic forget -q --tag virelo --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune || return 1
  offsite_restic check -q >/dev/null || { warn "restic check reported problems in the off-site repository"; return 1; }
  touch "$OFFSITE_STAMP"
  ok "Off-site copy up to date ($(offsite_restic snapshots -q --tag virelo --json | jq length) snapshots)"
}
