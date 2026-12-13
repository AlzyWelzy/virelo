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

# opt_value OPTION "$@": the option's value (the next argument). A missing value, or one that is itself an
# option (`--admin-email --cpu-only`), is an error instead of being taken as the value.
opt_value() {
  [[ $# -ge 2 && -n $2 && $2 != -* ]] || fail "$1 needs a value"
  printf '%s' "$2"
}

require_root() {
  [[ $EUID -eq 0 ]] || fail "run this with sudo: sudo $0 $*"
}

# The version of the code checked out here, for backup manifests. git refuses a checkout owned by another
# user ("dubious ownership") when run as root, as the backup timer does: mark this one safe for the call.
virelo_version() {
  local v tag
  v=$(git -c safe.directory="$VIRELO_ROOT" -C "$VIRELO_ROOT" describe --always --dirty 2>/dev/null) || v=""
  if [[ -z $v ]]; then
    tag=$(env_get VIRELO_IMAGE_TAG 2>/dev/null) || tag=""
    [[ -z $tag ]] || v="release-$tag"
  fi
  if [[ -z $v ]]; then
    v=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$VIRELO_ROOT/backend/src/virelo/__init__.py" 2>/dev/null) || v=""
  fi
  printf '%s' "${v:-unknown}"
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

# CDI (Container Device Interface) specs for the GPUs. The toolkit's nvidia-cdi-refresh service writes the
# first one, and regenerates it at boot and on driver changes. Without that service (older toolkits),
# install.sh writes the second, which persists across reboots but must be regenerated after a driver update.
# Docker reads both directories; doctor.sh checks both.
CDI_RUN_SPEC=/var/run/cdi/nvidia.yaml
CDI_ETC_SPEC=/etc/cdi/nvidia.yaml
cdi_refresh_available() {
  have systemctl && systemctl list-unit-files nvidia-cdi-refresh.service 2>/dev/null | grep -q '^nvidia-cdi-refresh'
}
cdi_fix_hint() {
  if cdi_refresh_available; then echo "sudo systemctl restart nvidia-cdi-refresh.service (regenerates $CDI_RUN_SPEC), then sudo systemctl restart docker"
  else echo "sudo nvidia-ctk cdi generate --output=$CDI_ETC_SPEC && sudo systemctl restart docker"; fi
}

# apt-get that waits for the package lock (unattended-upgrades often holds it for minutes after boot)
# instead of failing at once.
apt_get() { DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout="${VIRELO_APT_LOCK_TIMEOUT:-900}" "$@"; }

apt_install() {
  apt_get install -y -q --no-install-recommends "$@" >/dev/null
}

random_secret() { head -c "${1:-32}" /dev/urandom | base64 | tr -d '\n/+=' | head -c "${2:-48}"; }

# write_file MODE PATH [OWNER:GROUP] < content: write stdin to PATH atomically with this mode (and owner).
# Not `install -m MODE /dev/stdin PATH`: uutils coreutils (Ubuntu 26.04) cannot read a here-document that way.
write_file() {
  local mode=$1 path=$2 owner=${3:-} tmp
  tmp=$(mktemp "$(dirname "$path")/.tmp.XXXXXX")
  cat >"$tmp" && chmod "$mode" "$tmp" || { rm -f "$tmp"; return 1; }
  if [[ -n $owner ]]; then chown "$owner" "$tmp" || { rm -f "$tmp"; return 1; }; fi
  mv -f "$tmp" "$path"
}

# Key=value files (virelo.env, llm.env). Values are taken literally up to the end of the line, except that
# one pair of matching quotes around the whole value is removed (KEY="a b" and KEY='a b' read as a b), as
# Docker Compose does for its --env-file. kv_set writes values unquoted, and quotes a value only when it
# would otherwise read back differently (one that itself starts and ends with the same quote).
kv_unquote() { # kv_unquote VALUE -> VALUE without one pair of matching surrounding quotes
  local v=$1
  if [[ ${#v} -ge 2 && ( ( $v == \"*\" ) || ( $v == \'*\' ) ) ]]; then v=${v:1:${#v}-2}; fi
  printf '%s' "$v"
}

kv_quote() { # kv_quote VALUE -> how kv_set writes VALUE, so that kv_get returns it unchanged
  local v=$1
  if [[ ${#v} -ge 2 && $v == \"*\" ]]; then printf "'%s'" "$v"
  elif [[ ${#v} -ge 2 && $v == \'*\' ]]; then printf '"%s"' "$v"
  else printf '%s' "$v"; fi
}

kv_get() { # kv_get FILE KEY -> value
  [[ -f "$1" ]] || return 0
  local line
  line=$(grep -E "^$2=" "$1" | tail -1) || true
  [[ -n $line ]] || return 0
  kv_unquote "${line#*=}"
}

kv_set() { # kv_set FILE KEY VALUE (creates or replaces)
  local file=$1 key=$2 value
  value=$(kv_quote "$3")
  [[ -e $file ]] || : >"$file"
  # Unchanged: leave the file alone, so its modification time still says when a setting last changed
  # (restart_stale_mounts restarts the services that mount a file changed after they started).
  [[ $(grep -E "^$key=" "$file" | tail -1) == "$key=$value" ]] && return 0
  if grep -qE "^$key=" "$file"; then
    local tmp; tmp=$(mktemp)
    # The value goes through the environment: `awk -v` would turn backslashes in it into escape sequences.
    KV_VALUE=$value awk -v k="$key" 'BEGIN{FS=OFS="="; v=ENVIRON["KV_VALUE"]} $1==k{print k"="v; next} {print}' "$file" >"$tmp"
    cat "$tmp" >"$file"; rm -f "$tmp"
  else
    printf '%s=%s\n' "$key" "$value" >>"$file"
  fi
}

env_get() { kv_get "$VIRELO_ENV_FILE" "$1"; }        # env_get KEY -> value from the env file
env_set() { kv_set "$VIRELO_ENV_FILE" "$1" "$2"; }   # env_set KEY VALUE (creates or replaces)

env_default() { # env_default KEY VALUE: set only if missing
  [[ -n "$(env_get "$1")" ]] || env_set "$1" "$2"
}

# auto_set FILE KEY VALUE [LEGACY...]: a setting the installer derives from the hardware. It is recomputed
# on every run, unless the operator changed it by hand: the value chosen last time is remembered in
# virelo.env as <KEY>_AUTO, and a value that differs from it is kept (with a note). Before the first
# recorded choice, an empty value or one of the LEGACY values (what older installers wrote) counts as
# automatic.
auto_set() {
  local file=$1 key=$2 value=$3; shift 3
  local cur last auto=0 v
  cur=$(kv_get "$file" "$key"); last=$(env_get "${key}_AUTO")
  if [[ -z $cur || $cur == "$value" ]]; then auto=1
  elif [[ -n $last ]]; then [[ $cur == "$last" ]] && auto=1
  else for v in "$@"; do [[ $cur == "$v" ]] && auto=1; done; fi
  if (( auto )); then
    [[ $cur == "$value" ]] || info "$key: ${cur:-unset} -> $value"
    kv_set "$file" "$key" "$value"
  else
    info "$key=$cur kept (changed by hand; the installer would choose $value)"
  fi
  env_set "${key}_AUTO" "$value"
}

# ------------------------------------------------------------------ client address
# Is a Cloudflare tunnel (cloudflared) running on this host, as a service, a process or a container?
cloudflared_running() {
  pgrep -x cloudflared >/dev/null 2>&1 && return 0
  { command -v systemctl >/dev/null && systemctl list-units --type=service --state=active --no-legend 2>/dev/null \
      | grep -q cloudflared; } && return 0
  command -v docker >/dev/null && docker ps --format '{{.Image}}' 2>/dev/null | grep -q 'cloudflare/cloudflared'
}

# The client-address source that fits this host: Cloudflare's header when every request comes through a
# tunnel; otherwise X-Forwarded-For from the local reverse proxy (docs/cloudflare-tunnel.md#client-ip).
client_ip_source_for_host() {
  if cloudflared_running; then echo cloudflare; else echo x-forwarded-for; fi
}

# ------------------------------------------------------------------ compose
# Released images (install.sh/update.sh --use-release) come from compose.release.yaml on top of compose.yaml.
release_mode() { [[ -n "$(env_get VIRELO_IMAGE_TAG)" ]]; }

compose_profiles() { # compose_profiles "gpu,cpu" ARGS...: docker compose with exactly these profiles
  local list=$1; shift
  local args=(--project-directory "$VIRELO_ROOT" -f "$VIRELO_ROOT/compose.yaml") p
  release_mode && args+=(-f "$VIRELO_ROOT/compose.release.yaml")
  for p in ${list//,/ }; do args+=(--profile "$p"); done
  # Release mode runs only the verified, signed images: never build one locally, whatever the compose version
  # makes of the overlay's `build: !reset null`. Only up and create take --no-build; `run` has no such flag
  # ("unknown flag") and builds only when given --build.
  if release_mode && [[ ${1:-} =~ ^(up|create)$ ]]; then
    set -- "$1" --no-build "${@:2}"
  fi
  docker compose "${args[@]}" --env-file "$VIRELO_ENV_FILE" -p virelo "$@"
}

compose() { compose_profiles "$(env_get VIRELO_PROFILES)" "$@"; }

# Release images of versions other than the ones to keep (the running one and the one a rollback would use).
# Each update otherwise leaves the previous-but-one release behind (about 30 GB with the GPU images) until the
# disk passes the level at which new jobs pause. Images in use are left alone (docker rmi refuses them).
old_release_images() { # old_release_images KEEP_TAG...
  local reg tag keep img
  reg=$(env_get VIRELO_IMAGE_REGISTRY); reg=$(tr "[:upper:]" "[:lower:]" <<<"${reg:-ghcr.io/alzywelzy}")
  while read -r img; do
    tag=${img##*:}
    for keep in "$@"; do [[ -n $keep && $tag == "$keep" ]] && continue 2; done
    echo "$img"
  done < <(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E "^${reg//./\\.}/virelo-[a-z0-9-]+:[^:]+$")
}

prune_old_release_images() { # prune_old_release_images KEEP_TAG...
  local imgs n
  mapfile -t imgs < <(old_release_images "$@")
  (( ${#imgs[@]} )) || return 0
  n=$(docker rmi "${imgs[@]}" 2>/dev/null | grep '^Untagged:' | grep -vc '@' || true)  # one line per tag, one per digest
  ok "removed $n image(s) of older releases (kept: $*)"
}

# Warn before downloading new images when the disk is already near the level at which new jobs pause.
disk_preflight() {
  local pct resume
  pct=$(df --output=pcent "$VIRELO_DATA_DIR" 2>/dev/null | tail -1 | tr -dc 0-9)
  resume=$(env_get VIRELO_OPS_DISK_RESUME_PCT); resume=${resume:-85}
  [[ -n $pct ]] && (( pct >= resume )) || return 0
  warn "The data disk is ${pct}% full. New images need several GB, and at 90% Virelo pauses new jobs."
  warn "Free space first if you can: sudo docker builder prune -af (build cache), sudo docker image prune -a (unused images)."
}

# Docker Compose does not recreate a network whose settings changed while containers use it ("config has
# changed but it is still used ... not recreated"), and then cannot attach new containers to it. 0.5.0 made
# `backend` internal and gave `outbound` a fixed subnet, so an update would stop half-way. Before starting
# anything: if an existing Virelo network differs from compose.yaml (internal flag or subnet), stop the stack
# and remove those networks so `up` creates them again. Volumes and data are kept.
changed_networks() {
  local cfg name internal subnet have_internal have_subnet
  cfg=$(compose config --format json 2>/dev/null) || return 0
  while IFS=$'\t' read -r name internal subnet; do
    docker network inspect "$name" >/dev/null 2>&1 || continue
    have_internal=$(docker network inspect -f '{{.Internal}}' "$name")
    have_subnet=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$name")
    if [[ $have_internal != "$internal" ]] || { [[ -n $subnet ]] && [[ " $have_subnet " != *" $subnet "* ]]; }; then
      echo "$name"
    fi
  done < <(jq -r '.networks | to_entries[] | [.value.name, (.value.internal // false | tostring),
                 (.value.ipam.config[0].subnet // "")] | @tsv' <<<"$cfg")
}

migrate_networks() {
  local changed n users
  changed=$(changed_networks | tr '\n' ' '); changed=${changed% }
  [[ -n $changed ]] || return 0
  info "Docker networks changed in this version ($changed): stopping the stack to recreate them (data is kept)"
  compose_profiles "gpu,cpu,autocomplete" down --remove-orphans >/dev/null 2>&1 || true
  for n in $changed; do
    # `down` usually removed it already. (Callers run with set -e: no failing command may end this loop.)
    docker network inspect "$n" >/dev/null 2>&1 || continue
    # Anything still attached (a container of another profile, a leftover one-off run) holds the old network.
    users=$(docker network inspect -f '{{range .Containers}}{{.Name}} {{end}}' "$n" 2>/dev/null) || users=""
    if [[ -n ${users// } ]]; then docker rm -f $users >/dev/null 2>&1 || true; fi
    docker network rm "$n" >/dev/null 2>&1 || fail "could not remove Docker network $n (still in use: $(docker network inspect -f '{{range .Containers}}{{.Name}} {{end}}' "$n" 2>/dev/null)); stop what uses it and run this again"
  done
  ok "networks will be recreated: $changed"
}

# Docker Compose recreates a container when its compose configuration changes, but not when a file it
# bind-mounts changes: an update that edited prometheus.yml left Prometheus running the old one. After `up`,
# restart every running service with a mounted file newer than the container's start. Files count wherever
# they are (llm.env, ...); directories only inside the checkout, since data directories change all the time.
stale_mount_services() {
  local svc src cid started epoch
  declare -A seen=()
  while IFS=$'\t' read -r svc src; do
    [[ -n ${seen[$svc]:-} ]] && continue
    if [[ -f $src ]]; then :
    elif [[ -d $src && $src == "$VIRELO_ROOT"/* ]]; then :
    else continue; fi
    cid=$(compose ps -q "$svc" 2>/dev/null | head -1)
    [[ -n $cid ]] || continue
    started=$(docker inspect -f '{{.State.StartedAt}}' "$cid" 2>/dev/null) || continue
    epoch=$(date -d "$started" +%s 2>/dev/null) || continue
    if [[ -n $(find "$src" -type f -newermt "@$epoch" -print -quit 2>/dev/null) ]]; then
      seen[$svc]=1; echo "$svc"
    fi
  done < <(compose config --format json 2>/dev/null | jq -r '.services | to_entries[] | .key as $s
    | (.value.volumes // [])[] | select(.type == "bind") | [$s, .source] | @tsv')
}

restart_stale_mounts() { # returns 1 when nothing needed a restart
  local stale
  mapfile -t stale < <(stale_mount_services)
  (( ${#stale[@]} )) || return 1
  info "Restarting to load changed configuration files: ${stale[*]}"
  compose restart "${stale[@]}" >/dev/null || warn "restarting ${stale[*]} failed: ./infrastructure/install/stack.sh restart ${stale[*]}"
}

# stack_up TIMEOUT [compose up args]: start everything and wait until healthy, then restart services whose
# mounted configuration changed. When start-up fails, those restarts still happen, and start-up is tried once
# more: a service still running with old settings can be the reason another one failed. On one GPU, a lower
# VIRELO_LLM_GPU_MEMORY in llm.env frees the memory the embedding models need, but only once llm restarts.
stack_up() {
  local timeout=$1 rc=0; shift
  compose up -d --remove-orphans --wait --wait-timeout "$timeout" "$@" || rc=$?
  if restart_stale_mounts && (( rc )); then
    info "Starting again with the reloaded configuration"
    rc=0; compose up -d --remove-orphans --wait --wait-timeout "$timeout" "$@" || rc=$?
  fi
  return "$rc"
}

# Compose profiles. Of the hardware profiles (gpu, cpu) exactly one is active (VIRELO_PROFILES); autocomplete
# is optional. Switching between CPU and GPU mode, or turning autocomplete off, must not leave an inactive
# profile's containers running (they hold the `llm`/`embed`/`coder` aliases and GPU memory).
ALL_PROFILES=(gpu cpu autocomplete)

# The optional autocomplete model (install.sh --autocomplete; settings in gpu.sh).
coder_env_file() { echo "$VIRELO_DATA_DIR/config/coder.env"; }
autocomplete_on() { [[ ",$(env_get VIRELO_PROFILES)," == *",autocomplete,"* ]]; }

inactive_profile_services() { # services of hardware profiles that are not active now
  local active all
  # comm compares bytes: sort in the C locale too, or a locale's order (sandboxd before sandbox-image) makes comm
  # report active services as inactive, and remove_inactive_profile_containers would remove them.
  active=$(compose config --services 2>/dev/null | LC_ALL=C sort -u)
  [[ -n $active ]] || return 0   # never call everything inactive because the active config did not load
  # Every profile at once, minus the active ones. Not one inactive profile at a time: `autocomplete` alone is not
  # a valid project (coder depends on llm from `gpu`), so turning autocomplete off never removed coder.
  all=$(IFS=,; echo "${ALL_PROFILES[*]}")
  compose_profiles "$all" config --services 2>/dev/null | LC_ALL=C sort -u | LC_ALL=C comm -23 - <(printf '%s\n' "$active")
}

remove_inactive_profile_containers() {
  local svc stale=() existing
  existing=$(docker ps -a --filter label=com.docker.compose.project=virelo \
    --format '{{.Label "com.docker.compose.service"}}' 2>/dev/null | sort -u)
  while IFS= read -r svc; do
    [[ -n $svc ]] && grep -qxF "$svc" <<<"$existing" && stale+=("$svc")
  done < <(inactive_profile_services)
  (( ${#stale[@]} )) || return 0
  info "Removing containers of the inactive profile: ${stale[*]}"
  local all; all=$(IFS=,; echo "${ALL_PROFILES[*]}")
  compose_profiles "$all" rm --stop --force "${stale[@]}" >/dev/null
}
