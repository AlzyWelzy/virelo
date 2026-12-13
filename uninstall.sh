#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Remove Virelo from this machine.
#
#   sudo ./uninstall.sh                    # stop and remove containers and the boot service; keep all data
#   sudo ./uninstall.sh --remove-images    # also remove Virelo's container images
#   sudo ./uninstall.sh --purge-data       # ALSO delete $VIRELO_DATA_DIR except backups/, models/ and the
#                                          # backup password secrets/restic.password (asks to confirm)
#   sudo ./uninstall.sh --purge-everything # delete $VIRELO_DATA_DIR including backups and models
#
# Docker, the NVIDIA driver/toolkit and gVisor are left installed: other software may use them.
source "$(dirname "$0")/infrastructure/install/lib.sh"
require_root "$@"
IMAGES=0; PURGE=0; ALL=0; YES=0
for a in "$@"; do case $a in
  --remove-images) IMAGES=1 ;; --purge-data) PURGE=1 ;; --purge-everything) PURGE=1; ALL=1 ;;
  -y|--yes) YES=1 ;; *) fail "unknown option: $a" ;; esac; done

PASSFILE=$VIRELO_SECRETS_DIR/restic.password
if (( PURGE )); then
  # Deleting "everything under the data directory" is only safe when it really is one: never /, /srv, ...
  # (What --purge-data keeps, backups/ and the backup password, still marks one.)
  [[ $VIRELO_DATA_DIR == /?*/?* && $VIRELO_DATA_DIR != *..* ]] && {
    [[ -f $VIRELO_DATA_DIR/config/virelo.env || -f $PASSFILE || -d $VIRELO_DATA_DIR/backups/restic ]]
  } || fail "$VIRELO_DATA_DIR does not look like a Virelo data directory; nothing deleted"
fi
if (( PURGE && ! YES )); then
  what="$VIRELO_DATA_DIR (databases, files, secrets$( ((ALL)) && echo ', models AND backups, and the backup password'))"
  warn "This permanently deletes $what. It cannot be undone."
  (( ALL )) || warn "Kept: backups/, models/ and the backup password $PASSFILE (the backups cannot be read without it)."
  read -r -p "Type DELETE to continue: " answer; [[ $answer == DELETE ]] || fail "aborted"
fi

step "Stopping Virelo"
systemctl disable --now virelo.service 2>/dev/null || true
systemctl disable --now virelo-backup.timer virelo-backup-verify.timer 2>/dev/null || true
rm -f /etc/systemd/system/virelo.service /etc/systemd/system/virelo-backup{,-verify}.{service,timer}
systemctl daemon-reload
if [[ -r $VIRELO_ENV_FILE ]]; then
  # Both hardware profiles, so containers left from a CPU <-> GPU switch go too.
  compose_profiles "$(env_get VIRELO_PROFILES),gpu,cpu" down --remove-orphans || warn "compose down reported errors"
fi
ok "Containers and boot service removed"

# The images of every profile, read from the configuration or, when an earlier --purge-data deleted it, from the
# compose file's defaults; plus every Virelo release image, since the configuration names only the current
# release and an update keeps the previous one for a rollback.
virelo_images() {
  local reg=""
  if [[ -r $VIRELO_ENV_FILE ]]; then
    compose_profiles gpu,cpu,autocomplete config --images 2>/dev/null
    reg=$(env_get VIRELO_IMAGE_REGISTRY)
  else
    VIRELO_SESSION_SECRET=unused docker compose --project-directory "$VIRELO_ROOT" -f "$VIRELO_ROOT/compose.yaml" \
      --profile gpu --profile cpu --profile autocomplete --env-file /dev/null config --images 2>/dev/null
  fi
  reg=$(tr "[:upper:]" "[:lower:]" <<<"${reg:-ghcr.io/alzywelzy}")
  docker images --format '{{.Repository}}:{{.Tag}}' | grep -E "^${reg//./\\.}/virelo-[a-z0-9-]+:[^:]+$"
}
if (( IMAGES )); then
  step "Removing images"
  removed=0; kept=()
  # name:tag@digest (pinned by digest) is removed as name@digest.
  mapfile -t imgs < <(virelo_images | sed -E 's/^([^@]+):[^:@/]+@/\1@/' | sort -u)
  for img in "${imgs[@]}"; do
    docker image inspect "$img" >/dev/null 2>&1 || continue
    if docker rmi "$img" >/dev/null 2>&1; then removed=$((removed + 1)); else kept+=("$img"); fi
  done
  ok "Removed $removed image(s)"
  (( ${#kept[@]} == 0 )) || warn "Kept, in use by other containers: ${kept[*]}"
fi

if (( PURGE )); then
  step "Deleting data"
  if (( ALL )); then rm -rf --one-file-system "$VIRELO_DATA_DIR"
  else
    # The backups are kept, so the password that decrypts them must be kept too.
    find "$VIRELO_DATA_DIR" -mindepth 1 -maxdepth 1 ! -name backups ! -name models ! -name secrets -exec rm -rf --one-file-system {} +
    if [[ -d $VIRELO_SECRETS_DIR ]]; then
      find "$VIRELO_SECRETS_DIR" -mindepth 1 -maxdepth 1 ! -name restic.password ! -name restic-offsite.password \
        ! -name backup-offsite.env -exec rm -rf --one-file-system {} +
    fi
    info "Kept $VIRELO_DATA_DIR/backups and $VIRELO_DATA_DIR/models"
    if [[ -s $PASSFILE ]]; then
      warn "Kept the backup password $PASSFILE: without it the backups are unreadable. Copy it off this machine; delete it only together with the backups (--purge-everything)."
    fi
    if [[ -s $VIRELO_SECRETS_DIR/backup-offsite.env ]]; then
      warn "Kept the off-site backup settings and password in $VIRELO_SECRETS_DIR (backup-offsite.env, restic-offsite.password). The off-site repository itself is not touched."
    fi
  fi
  ok "Data deleted"
elif [[ -d $VIRELO_DATA_DIR ]]; then
  info "Data kept in $VIRELO_DATA_DIR. Reinstall with: sudo ./install.sh"
fi
