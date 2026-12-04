# SPDX-License-Identifier: AGPL-3.0-or-later
# Shared helpers for Virelo's install/doctor/update/backup/restore/uninstall scripts.
# shellcheck shell=bash

set -Eeuo pipefail

VIRELO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VIRELO_DATA_DIR="${VIRELO_DATA_DIR:-/srv/virelo}"
VIRELO_ENV_FILE="${VIRELO_ENV_FILE:-$VIRELO_DATA_DIR/config/virelo.env}"
# shellcheck disable=SC2034  # used by the scripts that source this file
VIRELO_SECRETS_DIR="$VIRELO_DATA_DIR/secrets"

if [[ -t 1 ]]; then
  C_RESET=$'\e[0m'; C_BOLD=$'\e[1m'; C_RED=$'\e[31m'; C_GREEN=$'\e[32m'; C_YELLOW=$'\e[33m'; C_BLUE=$'\e[34m'
else
  C_RESET=""; C_BOLD=""; C_RED=""; C_GREEN=""; C_YELLOW=""; C_BLUE=""
fi

step()  { printf '\n%s==> %s%s\n' "$C_BOLD$C_BLUE" "$*" "$C_RESET"; }
info()  { printf '    %s\n' "$*"; }
ok()    { printf '    %s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn()  { printf '    %s!%s %s\n' "$C_YELLOW" "$C_RESET" "$*" >&2; }
fail()  { printf '%sERROR:%s %s\n' "$C_RED$C_BOLD" "$C_RESET" "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

require_root() {
  [[ $EUID -eq 0 ]] || fail "run this with sudo: sudo $0 $*"
}

# The unprivileged account that owns the checkout and runs docker commands.
target_user() {
  if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]]; then echo "$SUDO_USER"
  else stat -c %U "$VIRELO_ROOT"; fi
}

os_id()      { . /etc/os-release; echo "${ID}"; }
os_codename(){ . /etc/os-release; echo "${VERSION_CODENAME:-}"; }
os_version() { . /etc/os-release; echo "${VERSION_ID:-}"; }

nvidia_gpu_present()    { have lspci && [[ -n $(lspci -d 10de: 2>/dev/null) ]]; }
nvidia_driver_loaded()  { have nvidia-smi && nvidia-smi -L >/dev/null 2>&1; }
gpu_count()             { nvidia_driver_loaded && nvidia-smi -L | wc -l || echo 0; }

apt_install() {
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "$@" >/dev/null
}

random_secret() { head -c "${1:-32}" /dev/urandom | base64 | tr -d '\n/+=' | head -c "${2:-48}"; }

env_get() { # env_get KEY -> value from the env file
  [[ -f "$VIRELO_ENV_FILE" ]] || return 0
  grep -E "^$1=" "$VIRELO_ENV_FILE" | tail -1 | cut -d= -f2- || true
}

env_set() { # env_set KEY VALUE (creates or replaces)
  local key=$1 value=$2
  touch "$VIRELO_ENV_FILE"
  if grep -qE "^$key=" "$VIRELO_ENV_FILE"; then
    local tmp; tmp=$(mktemp)
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$VIRELO_ENV_FILE" >"$tmp"
    cat "$tmp" >"$VIRELO_ENV_FILE"; rm -f "$tmp"
  else
    printf '%s=%s\n' "$key" "$value" >>"$VIRELO_ENV_FILE"
  fi
}

env_default() { # env_default KEY VALUE: set only if missing
  [[ -n "$(env_get "$1")" ]] || env_set "$1" "$2"
}

compose() {
  local profiles=()
  local p
  for p in $(env_get VIRELO_PROFILES | tr ',' ' '); do profiles+=(--profile "$p"); done
  docker compose --project-directory "$VIRELO_ROOT" -f "$VIRELO_ROOT/compose.yaml" \
    --env-file "$VIRELO_ENV_FILE" -p virelo "${profiles[@]}" "$@"
}
