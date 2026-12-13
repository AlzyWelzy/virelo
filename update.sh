#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Update Virelo to the latest code on the current branch, with a backup first.
#
#   sudo ./update.sh                       # backup, pull, rebuild, download new models, migrate, restart, health check
#   sudo ./update.sh --no-backup
#   sudo ./update.sh --no-pull             # rebuild/restart the checked-out code only
#   sudo ./update.sh --use-release 1.2.4   # move to the signed release 1.2.4 (checks out tag v1.2.4)
#
# If anything fails after the code changed, it prints the exact commands to roll back.
source "$(dirname "$0")/infrastructure/install/lib.sh"
source "$VIRELO_ROOT/infrastructure/install/images.sh"
source "$VIRELO_ROOT/infrastructure/install/models.sh"
require_root "$@"
BACKUP=1; PULL=1; RELEASE=""
while [[ $# -gt 0 ]]; do
  case $1 in
    --no-backup) BACKUP=0; shift ;;
    --no-pull) PULL=0; shift ;;
    --use-release) RELEASE=$(opt_value "$@"); RELEASE=$(normalize_version "$RELEASE"); shift 2 ;;
    -h|--help) sed -n '3,10p' "$0"; exit 0 ;;
    *) fail "unknown option: $1" ;;
  esac
done
USER_NAME=$(target_user)
# sudo resets the environment: keep a non-default data directory (doctor.sh reads it).
as_user() { sudo -u "$USER_NAME" VIRELO_DATA_DIR="$VIRELO_DATA_DIR" "$@"; }
MIGRATIONS=backend/src/virelo/db/migrations/versions

# ------------------------------------------------------------------ what we are updating from
IS_GIT=0; [[ -d $VIRELO_ROOT/.git ]] && IS_GIT=1
BEFORE=unknown; BRANCH=""
if (( IS_GIT )); then
  BEFORE=$(git -C "$VIRELO_ROOT" rev-parse HEAD)
  BRANCH=$(git -C "$VIRELO_ROOT" symbolic-ref -q --short HEAD || true)   # empty on a detached HEAD
fi
BEFORE_TAG=$(env_get VIRELO_IMAGE_TAG)   # release in use before, if any
SNAPSHOT=""
CHANGED=0

# The rollback procedure for the state we are in, with real commit and snapshot ids.
print_rollback() {
  local root=$VIRELO_ROOT migrations_changed=0 after
  after=$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)
  if (( IS_GIT )) && [[ $after != "$BEFORE" ]] \
     && ! git -C "$root" diff --quiet "$BEFORE" "$after" -- "$MIGRATIONS" 2>/dev/null; then
    migrations_changed=1
  fi
  echo >&2
  warn "To roll back to the version you had before ($(git -C "$root" rev-parse --short "$BEFORE" 2>/dev/null || echo "$BEFORE")${BEFORE_TAG:+, release $BEFORE_TAG}):"
  local now_tag; now_tag=$(env_get VIRELO_IMAGE_TAG)
  {
    echo "    cd $root"
    # 0. stop with these scripts: an older version cannot recreate Docker networks this one changed while
    #    containers use them (0.5.0 -> 0.4.0 failed that way); the steps below start the stack again
    echo "    sudo ./infrastructure/install/stack.sh down"
    # 1. the code
    if (( IS_GIT )) && [[ $after != "$BEFORE" ]]; then
      if [[ -n $BRANCH ]]; then
        echo "    sudo -u $USER_NAME git checkout $BRANCH && sudo -u $USER_NAME git reset --keep $BEFORE   # stays on $BRANCH"
      else
        echo "    sudo -u $USER_NAME git checkout --detach $BEFORE"
      fi
    fi
    # 2. the images, 3. the data (restore.sh starts the stack with what steps 1-2 set up)
    if (( migrations_changed )); then
      if [[ -n $BEFORE_TAG ]]; then
        [[ $now_tag == "$BEFORE_TAG" ]] || echo "    sudo ./install.sh --use-release $BEFORE_TAG --skip-stack"
      else
        [[ -z $now_tag ]] || echo "    sudo ./install.sh --build-from-source --skip-stack"
        echo "    sudo ./infrastructure/install/stack.sh build"
      fi
      echo "    # this update changed the database schema: the old version needs the pre-update data"
      if [[ -n $SNAPSHOT ]]; then echo "    sudo ./restore.sh $SNAPSHOT --yes"
      else echo "    sudo ./restore.sh --list   # no backup was taken (--no-backup): use the last one from before the update"
           echo "    sudo ./restore.sh <snapshot-id> --yes"; fi
    elif [[ -n $BEFORE_TAG ]]; then
      echo "    sudo ./install.sh --use-release $BEFORE_TAG   # verifies, pulls and starts that release"
    else
      [[ -z $now_tag ]] || echo "    sudo ./install.sh --build-from-source --skip-stack"
      echo "    sudo ./infrastructure/install/stack.sh build"
      echo "    sudo ./infrastructure/install/stack.sh up"
    fi
    echo "    ./doctor.sh"
  } >&2
  [[ -n $BRANCH ]] && info "Afterwards, sudo ./update.sh moves forward again once the problem is fixed upstream." >&2
  return 0
}

on_exit() {
  local rc=$?
  (( rc != 0 && CHANGED )) && print_rollback
  return "$rc"
}
trap on_exit EXIT

# ------------------------------------------------------------------ rollback images
# The printed rollback starts the release in use now from the images on this machine. Make sure they are
# here (verified, like any release download) before anything changes, so that rollback cannot fail on a
# missing image.
if [[ -n $BEFORE_TAG ]] && release_mode; then
  missing=0
  while IFS= read -r img; do
    [[ -n $img ]] && ! docker image inspect "$img" >/dev/null 2>&1 && missing=$((missing + 1))
  done < <(compose config --images | sort -u)
  if (( missing )); then
    step "Downloading the $missing missing image(s) of $BEFORE_TAG, for a rollback"
    verify_release_images
    pull_missing_images
  fi
fi

# ------------------------------------------------------------------ backup
if (( BACKUP )); then
  step "Backup before update"
  # Exit code 3: the local snapshot was taken but the off-site copy failed. The update can go on (the
  # rollback point is local); any other failure stops it here, before anything changed.
  rc=0; VIRELO_BACKUP_PRE_UPDATE=1 "$VIRELO_ROOT/backup.sh" || rc=$?
  if (( rc == 3 )); then warn "the off-site copy failed; continuing with the local snapshot"
  elif (( rc != 0 )); then fail "the backup failed (exit $rc); nothing was changed. Fix it, or run with --no-backup"; fi
  SNAPSHOT=$(cat "$VIRELO_DATA_DIR/backups/last-snapshot" 2>/dev/null || true)
  [[ -n $SNAPSHOT ]] && info "Rollback point: snapshot $SNAPSHOT, commit $(git -C "$VIRELO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
fi

# ------------------------------------------------------------------ code
if (( PULL )) || [[ -n $RELEASE ]]; then
  (( IS_GIT )) || { [[ -n $RELEASE ]] && warn "$VIRELO_ROOT is not a git checkout: make sure it holds the v$RELEASE source"; }
fi
if (( IS_GIT )) && { (( PULL )) || [[ -n $RELEASE ]]; }; then
  [[ -z $(as_user git -C "$VIRELO_ROOT" status --porcelain --untracked-files=no) ]] \
    || fail "local changes in $VIRELO_ROOT; commit or stash them first"
  if [[ -n $RELEASE ]]; then
    step "Fetching release v$RELEASE"
    # git runs as the checkout's owner: "Permission denied" usually means `sudo git ...` left root-owned files.
    git_hint="git runs as $USER_NAME here; if it said \"Permission denied\", files in .git belong to another user (after \`sudo git ...\`?): sudo chown -R $USER_NAME: $VIRELO_ROOT"
    as_user git -C "$VIRELO_ROOT" fetch --tags --quiet || fail "git fetch failed; nothing was changed. $git_hint"
    git -C "$VIRELO_ROOT" rev-parse -q --verify "refs/tags/v$RELEASE" >/dev/null || fail "no tag v$RELEASE"
    as_user git -C "$VIRELO_ROOT" checkout --quiet --detach "v$RELEASE" || fail "git checkout v$RELEASE failed. $git_hint"
    CHANGED=1
  else
    step "Fetching the latest code"
    [[ -n $BRANCH ]] || fail "detached HEAD (after a rollback or a release checkout): git checkout <branch>, or use --use-release / --no-pull"
    as_user git -C "$VIRELO_ROOT" pull --ff-only || fail "git pull failed; nothing was changed. If it said \"Permission denied\", files in .git belong to another user than $USER_NAME (after \`sudo git ...\`?): sudo chown -R $USER_NAME: $VIRELO_ROOT"
    CHANGED=1
  fi
elif (( PULL )); then
  fail "$VIRELO_ROOT is not a git checkout; use --no-pull"
fi
# Something to roll back only if the code or the release changed.
if [[ $(git -C "$VIRELO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown) == "$BEFORE" && ${RELEASE:-$BEFORE_TAG} == "$BEFORE_TAG" ]]; then
  CHANGED=0
else
  CHANGED=1
fi
info "Version: $(git -C "$VIRELO_ROOT" rev-parse --short "$BEFORE" 2>/dev/null || echo "$BEFORE") -> $(git -C "$VIRELO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
[[ -n $RELEASE ]] && use_release "$RELEASE"

# ------------------------------------------------------------------ host, images, models, restart
step "Re-applying host configuration"
# Keeps the install's mode (--cpu-only is remembered in virelo.env) and recomputes GPU-derived settings.
"$VIRELO_ROOT/install.sh" --skip-stack -y >/dev/null || fail "install.sh --skip-stack failed; run it to see why"
ok "host and configuration up to date"
# Installs from before the weekly restore test have only the daily backup timer: add the weekly one.
if [[ -f /etc/systemd/system/virelo-backup.timer && ! -f /etc/systemd/system/virelo-backup-verify.timer ]]; then
  "$VIRELO_ROOT/backup.sh" --install-timer >/dev/null && ok "weekly restore test timer added"
fi
CPU_ONLY=0; [[ $(env_get VIRELO_PROFILES) == *cpu* ]] && CPU_ONLY=1

disk_preflight
prepare_images --pull-base
# Before anything starts (model downloads start the egress proxy): networks whose settings changed.
migrate_networks
# New versions can need models the old one did not (install.sh --skip-stack does not download them).
pull_models

step "Restarting"
# Stops the other hardware profile's containers; the migrate job runs before api/worker start.
"$VIRELO_ROOT/infrastructure/install/stack.sh" up

step "Health check"
if ! as_user "$VIRELO_ROOT/doctor.sh"; then
  warn "doctor reported problems. If only llm is still starting, wait a few minutes and run ./doctor.sh again."
  print_rollback
fi
# Keep this release's images and the ones a rollback would use; older releases only take disk space.
if release_mode && [[ -n $BEFORE_TAG ]]; then prune_old_release_images "$(env_get VIRELO_IMAGE_TAG)" "$BEFORE_TAG"; fi
CHANGED=0
