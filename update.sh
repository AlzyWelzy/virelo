#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Update Virelo to the latest code on the current branch, with a backup first.
#
#   sudo ./update.sh               # backup, pull, rebuild, migrate, restart, health check
#   sudo ./update.sh --no-backup
#   sudo ./update.sh --no-pull     # rebuild/restart the checked-out code only
source "$(dirname "$0")/infrastructure/install/lib.sh"
require_root "$@"
BACKUP=1; PULL=1
for a in "$@"; do case $a in --no-backup) BACKUP=0 ;; --no-pull) PULL=0 ;; *) fail "unknown option: $a" ;; esac; done
USER_NAME=$(target_user)

before=$(git -C "$VIRELO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)
if (( BACKUP )); then step "Backup before update"; "$VIRELO_ROOT/backup.sh"; fi
if (( PULL )); then
  step "Fetching the latest code"
  [[ -d $VIRELO_ROOT/.git ]] || fail "$VIRELO_ROOT is not a git checkout; use --no-pull"
  [[ -z $(sudo -u "$USER_NAME" git -C "$VIRELO_ROOT" status --porcelain --untracked-files=no) ]] \
    || fail "local changes in $VIRELO_ROOT; commit or stash them first"
  sudo -u "$USER_NAME" git -C "$VIRELO_ROOT" pull --ff-only
fi
after=$(git -C "$VIRELO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)
info "Version: $before -> $after"

step "Re-applying host configuration"
"$VIRELO_ROOT/install.sh" --skip-stack -y >/dev/null || fail "install.sh --skip-stack failed; run it to see why"
ok "host and configuration up to date"

step "Building and restarting"
compose pull --ignore-buildable -q
compose build --pull -q
# The migrate job runs before api/worker start (depends_on), applying database migrations.
"$VIRELO_ROOT/infrastructure/install/stack.sh" up
step "Health check"
sudo -u "$USER_NAME" "$VIRELO_ROOT/doctor.sh" || warn "doctor reported problems. Roll back with: sudo ./restore.sh latest (and git checkout $before)"
