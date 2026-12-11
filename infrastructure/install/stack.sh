#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Thin wrapper around docker compose with Virelo's env file and profiles.
#   stack.sh up            start everything and wait until healthy (used by virelo.service); first removes
#                          containers of the hardware profile not in use (after a CPU <-> GPU switch), and
#                          afterwards restarts services whose mounted configuration files changed
#   stack.sh down          stop everything
#   stack.sh <compose args>  e.g. stack.sh ps, stack.sh logs -f api, stack.sh exec api virelo-cli --help
source "$(dirname "$0")/lib.sh"
case "${1:-}" in
  up)   shift; remove_inactive_profile_containers; migrate_networks
        compose up -d --remove-orphans --wait --wait-timeout "${VIRELO_WAIT_TIMEOUT:-1200}" "$@"; rc=$?
        restart_stale_mounts; exit $rc ;;
  down) shift; compose down "$@" ;;
  *)    compose "$@" ;;
esac
