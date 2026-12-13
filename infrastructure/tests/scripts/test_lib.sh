#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# lib.sh: key=value files, hardware-derived settings (auto_set), and the inactive-profile cleanup.
source "$(dirname "$0")/assert.sh"
t_sandbox
source "$(dirname "$0")/../../install/lib.sh"
set +e

# kv_get / kv_set
f=$T_TMP/x.env
kv_set "$f" A 1; kv_set "$f" B 'two words'; kv_set "$f" A 3
t_eq 3 "$(kv_get "$f" A)" "kv_set replaces"
t_eq 'two words' "$(kv_get "$f" B)" "values with spaces"
t_eq 2 "$(grep -c . "$f")" "no duplicate keys"
kv_set "$f" URL 'http://x/?a=b=c'
t_eq 'http://x/?a=b=c' "$(kv_get "$f" URL)" "values containing ="
t_eq "" "$(kv_get "$T_TMP/missing.env" A)" "missing file reads empty"
# Replacing a value keeps backslashes, & and | literally (awk -v used to read "\n" as a newline).
kv_set "$f" P 'first'; kv_set "$f" P 'C:\new\temp & a|b \\ "q"'
t_eq 'C:\new\temp & a|b \\ "q"' "$(kv_get "$f" P)" "kv_set keeps backslashes when replacing"
t_eq 4 "$(grep -c . "$f")" "kv_set adds no lines when replacing"
# Quotes around a whole value are not part of it (as for Docker Compose); kv_set round-trips any value.
printf '%s\n' 'Q1="a b"' "Q2='c d'" 'Q3="unbalanced' 'Q4=x "y" z' 'Q5=""' >>"$f"
t_eq 'a b' "$(kv_get "$f" Q1)" "kv_get strips double quotes"
t_eq 'c d' "$(kv_get "$f" Q2)" "kv_get strips single quotes"
t_eq '"unbalanced' "$(kv_get "$f" Q3)" "kv_get keeps an unmatched quote"
t_eq 'x "y" z' "$(kv_get "$f" Q4)" "kv_get keeps inner quotes"
t_eq '' "$(kv_get "$f" Q5)" "an empty quoted value reads empty"
for v in '"quoted"' "'single'" '"' "it's" 'plain'; do
  kv_set "$f" RT "$v"; t_eq "$v" "$(kv_get "$f" RT)" "kv_set/kv_get round-trip of $v"
done
t_eq 'c d' "$(kv_unquote "'c d'")" "kv_unquote"
# Setting a value it already has leaves the file untouched (its mtime tells restart_stale_mounts it changed).
kv_set "$f" SAME 'x y'; touch -d '2001-01-01' "$f"; kv_set "$f" SAME 'x y'
t_eq 2001 "$(date -r "$f" +%Y)" "kv_set leaves an unchanged file alone"
kv_set "$f" SAME 'z'
t_not "kv_set writes a changed value" test "$(date -r "$f" +%Y)" = 2001
# The backup manifest's version: git refuses a checkout owned by someone else when run as root; the release
# tag or the package version stand in when git cannot tell.
git() { return 128; }
kv_set "$VIRELO_ENV_FILE" VIRELO_IMAGE_TAG 1.2.3
t_eq release-1.2.3 "$(virelo_version)" "version from the release tag without git"
kv_set "$VIRELO_ENV_FILE" VIRELO_IMAGE_TAG ''
t_contains "." "$(virelo_version)" "version from the package without git or a release"
unset -f git

# opt_value: an option's value, never the next option
t_eq "x@y.z" "$(opt_value --admin-email x@y.z --cpu-only)" "opt_value returns the value"
t_not "opt_value refuses a following option" bash -c 'source "$1"; opt_value --admin-email --cpu-only' _ "$(dirname "$0")/../../install/lib.sh"
t_not "opt_value refuses a missing value" bash -c 'source "$1"; opt_value --public-url' _ "$(dirname "$0")/../../install/lib.sh"
# install.sh checks its options before it needs root.
ROOT_DIR=$(cd "$(dirname "$0")/../../.." && pwd)
out=$(bash "$ROOT_DIR/install.sh" --admin-email --cpu-only 2>&1); t_contains "--admin-email needs a value" "$out" "install.sh: flag as a value refused"
out=$(bash "$ROOT_DIR/install.sh" --public-url 2>&1); t_contains "--public-url needs a value" "$out" "install.sh: trailing flag refused"
out=$(bash "$ROOT_DIR/install.sh" --public-url ftp://x 2>&1); t_contains "must start with https://" "$out" "install.sh: odd URL refused"

# doctor.sh --json is valid JSON (no daemon, no GPU, no jq needed) and refuses unknown options
t_stub docker 'exit 1'
out=$(bash "$ROOT_DIR/doctor.sh" -v 2>&1); t_contains "unknown option: -v" "$out" "doctor: unknown option refused"
json=$(PATH="$T_TMP/bin:/usr/bin:/bin" bash "$ROOT_DIR/doctor.sh" --json 2>/dev/null)
t_ok "doctor --json parses" python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["checks"] and d["failures"] >= 1' "$json"

# auto_set: recomputed while untouched, kept once changed by hand
auto_set "$VIRELO_ENV_FILE" VIRELO_MEDIA_GPU 1 >/dev/null
t_eq 1 "$(env_get VIRELO_MEDIA_GPU)" "auto_set sets a missing value"
auto_set "$VIRELO_ENV_FILE" VIRELO_MEDIA_GPU 0 >/dev/null
t_eq 0 "$(env_get VIRELO_MEDIA_GPU)" "auto_set follows the hardware (2 GPUs -> 1)"
env_set VIRELO_MEDIA_GPU 2
out=$(auto_set "$VIRELO_ENV_FILE" VIRELO_MEDIA_GPU 1)
t_eq 2 "$(env_get VIRELO_MEDIA_GPU)" "auto_set keeps a hand-edited value"
t_contains "kept" "$out" "auto_set says it kept it"
# Before the first recorded choice: legacy installer values count as automatic, others as hand-set.
llm=$T_TMP/llm.env; kv_set "$llm" VIRELO_LLM_GPU_MEMORY 0.78
auto_set "$llm" VIRELO_LLM_GPU_MEMORY 0.84 0.90 0.78 >/dev/null
t_eq 0.84 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "legacy 0.78 is replaced"
t_eq 0.84 "$(env_get VIRELO_LLM_GPU_MEMORY_AUTO)" "choice recorded in virelo.env"
kv_set "$llm" X_MEM 0.5
auto_set "$llm" X_MEM 0.84 0.90 0.78 >/dev/null
t_eq 0.5 "$(kv_get "$llm" X_MEM)" "non-legacy value without a record is kept"

# release_mode / compose files
t_not "no release by default" release_mode
env_set VIRELO_IMAGE_TAG 1.2.3
t_ok "release mode when a tag is set" release_mode
env_set VIRELO_IMAGE_TAG ""
t_not "empty tag means build from source" release_mode
# In release mode up/create get --no-build; `run` must not (docker compose run has no such flag: "unknown flag").
t_stub docker 'echo "$*"'
env_set VIRELO_IMAGE_TAG 1.2.3
t_contains "-f $VIRELO_ROOT/compose.release.yaml" "$(compose_profiles cpu up -d api)" "release mode adds the release overlay"
t_contains "up --no-build -d api" "$(compose_profiles cpu up -d api)" "release mode: up gets --no-build"
t_contains "create --no-build" "$(compose_profiles cpu create)" "release mode: create gets --no-build"
t_contains "run --rm --no-deps migrate" "$(compose_profiles cpu run --rm --no-deps migrate)" "release mode: run unchanged"
t_not "release mode: run never gets --no-build" grep -q -- --no-build <<<"$(compose_profiles cpu run --rm migrate)"
env_set VIRELO_IMAGE_TAG ""
t_not "source mode: no --no-build" grep -q -- --no-build <<<"$(compose_profiles cpu up -d)"
rm -f "$T_TMP/bin/docker"

# CDI
t_eq /var/run/cdi/nvidia.yaml "$CDI_RUN_SPEC" "refresh-service spec path"
t_eq /etc/cdi/nvidia.yaml "$CDI_ETC_SPEC" "fallback spec path"
grep -q 'CDI_ETC_SPEC\|CDI_RUN_SPEC' "$VIRELO_ROOT/install.sh" && ! grep -qE 'cdi generate --output=/' "$VIRELO_ROOT/install.sh" "$VIRELO_ROOT/doctor.sh"
t_ok "install.sh/doctor.sh use the shared CDI paths" test $? -eq 0

# write_file: here-documents written atomically with a mode (uutils' install cannot read /dev/stdin).
w=$T_TMP/unit.service
write_file 640 "$w" <<UNIT
[Unit]
Description=$((1 + 1)) units
UNIT
t_eq "[Unit]
Description=2 units" "$(cat "$w")" "write_file writes a here-document"
t_eq 640 "$(stat -c %a "$w" 2>/dev/null || stat -f %Lp "$w")" "write_file sets the mode"
echo replaced | write_file 600 "$w"
t_eq replaced "$(cat "$w")" "write_file replaces an existing file"
t_eq "" "$(find "$T_TMP" -name '.tmp.*')" "write_file leaves no temporary file"

# Inactive-profile services, from the real compose file (needs the docker compose CLI, no daemon).
if docker compose version >/dev/null 2>&1; then
  for k in POSTGRES_PASSWORD VIRELO_DB_APP_PASSWORD SEAWEEDFS_SECRET_KEY GRAFANA_ADMIN_PASSWORD VIRELO_SESSION_SECRET; do env_set "$k" x; done
  env_set VIRELO_PROFILES cpu
  inactive=$(inactive_profile_services | tr '\n' ' ')
  for svc in llm embed rerank comfyui speech dcgm-exporter coder; do t_contains " $svc " " $inactive" "cpu mode: $svc is inactive"; done
  t_eq yes "$([[ " $inactive" != *" llm-cpu "* && " $inactive" != *" api "* ]] && echo yes)" "cpu mode: llm-cpu and api stay"
  env_set VIRELO_PROFILES gpu,autocomplete
  inactive=$(inactive_profile_services | tr '\n' ' ')
  t_eq "embed-cpu llm-cpu rerank-cpu " "$inactive" "gpu mode with autocomplete: the cpu services are inactive"
  # Autocomplete turned off (or one GPU left): coder goes too. `autocomplete` alone is not a valid project.
  env_set VIRELO_PROFILES gpu
  inactive=$(inactive_profile_services | tr '\n' ' ')
  t_eq "coder embed-cpu llm-cpu rerank-cpu " "$inactive" "gpu mode without autocomplete: coder and the cpu services are inactive"
  # comm needs byte order; en_US sorts sandboxd before sandbox-image. Same answer, and no sort-order warnings.
  if locale -a 2>/dev/null | grep -qiE '^en_US\.utf-?8$'; then
    t_eq "coder embed-cpu llm-cpu rerank-cpu " "$(LC_ALL=en_US.UTF-8 inactive_profile_services 2>/dev/null | tr '\n' ' ')" \
      "gpu mode, en_US locale: the inactive services"
    t_eq "" "$(LC_ALL=en_US.UTF-8 inactive_profile_services 2>&1 >/dev/null)" "en_US locale: comm sees sorted input"
  else
    t_skip "no en_US.UTF-8 locale: locale sort-order test"
  fi
else
  t_skip "docker compose not available: inactive-profile tests"
fi
# migrate_networks: a network whose internal flag or subnet changed is removed (after stopping the stack) so
# `up` recreates it; unchanged and not-yet-created networks are left alone.
  NETLOG=$T_TMP/net.log; : >"$NETLOG"
  compose() { [[ $1 == config ]] && cat <<'JSON'
{"networks": {"backend": {"name": "virelo_backend", "internal": true},
  "edge": {"name": "virelo_edge"},
  "outbound": {"name": "virelo_outbound", "internal": true, "ipam": {"config": [{"subnet": "10.253.53.0/24"}]}},
  "web": {"name": "virelo_web", "internal": true}}}
JSON
  }
  compose_profiles() { echo "compose $*" >>"$NETLOG"; }
  env_get() { echo gpu; }
  docker() {
    case "$1 $2" in
      "network inspect")
        local fmt=${4:-} name=${!#}
        case $name in virelo_web) return 1 ;; esac  # not created yet
        case $fmt in
          *Internal*) case $name in virelo_outbound) echo true ;; *) echo false ;; esac ;;
          *Subnet*) case $name in virelo_outbound) echo "172.24.0.0/16 " ;; *) echo "172.18.0.0/16 " ;; esac ;;
          *Containers*) case $name in virelo_backend) echo "virelo-llm-cpu-1 " ;; esac ;;
        esac ;;
      "network rm") echo "rm $3" >>"$NETLOG" ;;
      "rm -f") echo "rm-container ${*:3}" >>"$NETLOG" ;;
    esac
  }
  t_eq "virelo_backend virelo_outbound" "$(changed_networks | tr '\n' ' ' | sed 's/ $//')" "changed_networks finds internal and subnet changes"
  migrate_networks >/dev/null
  t_eq "compose gpu,cpu,autocomplete down --remove-orphans|rm-container virelo-llm-cpu-1|rm virelo_backend|rm virelo_outbound" \
    "$(paste -sd'|' "$NETLOG")" "migrate_networks stops the stack and removes only the changed networks"
  # As stack.sh runs it (set -e), when `down` already removed the networks.
  : >"$NETLOG"
  docker() { case "$1 $2" in "network inspect") return 1 ;; "network rm") echo "rm $3" >>"$NETLOG"; return 1 ;; esac; }
  changed_networks() { echo virelo_backend; }
  t_eq "finished" "$(set -e; migrate_networks >/dev/null; echo finished)" "migrate_networks survives set -e when down removed the networks"
  t_eq "compose gpu,cpu,autocomplete down --remove-orphans" "$(cat "$NETLOG")" "a network down already removed is not removed again"
  : >"$NETLOG"
  changed_networks() { :; }
  migrate_networks >/dev/null
  t_eq "" "$(cat "$NETLOG")" "nothing changed: the stack is not stopped"
unset -f compose compose_profiles env_get docker changed_networks
source "$(dirname "$0")/../../install/lib.sh"; set +e

# old_release_images: release images other than the kept tags; local builds, other repositories and look-alike
# registries are left alone.
docker() {
  [[ $1 == images ]] && printf '%s\n' ghcr.io/alzywelzy/virelo-backend:0.1.0 ghcr.io/alzywelzy/virelo-backend:0.4.0 \
    ghcr.io/alzywelzy/virelo-backend:0.5.0 ghcr.io/alzywelzy/virelo-comfyui:0.4.0 ghcr.io/alzywelzy/virelo-web:0.5.0-rc.2 \
    virelo/backend:local ghcrXio/alzywelzy/virelo-backend:0.1.0 postgres:19 ghcr.io/alzywelzy/other:0.1.0
}
env_get() { echo ""; }
t_eq "ghcr.io/alzywelzy/virelo-backend:0.1.0 ghcr.io/alzywelzy/virelo-web:0.5.0-rc.2" \
  "$(old_release_images 0.5.0 0.4.0 | tr '\n' ' ' | sed 's/ $//')" "old_release_images keeps the running and rollback releases"
t_eq "" "$(old_release_images 0.1.0 0.4.0 0.5.0 0.5.0-rc.2)" "nothing to remove when every tag is kept"
unset -f docker env_get
source "$(dirname "$0")/../../install/lib.sh"; set +e

# client_ip_source_for_host: Cloudflare's header only when a cloudflared tunnel runs here (process, service
# or container); otherwise X-Forwarded-For.
pgrep() { return 1; }; systemctl() { return 0; }; docker() { return 0; }
t_eq x-forwarded-for "$(client_ip_source_for_host)" "no tunnel: x-forwarded-for"
pgrep() { [[ $* == "-x cloudflared" ]]; }
t_eq cloudflare "$(client_ip_source_for_host)" "a cloudflared process: cloudflare"
pgrep() { return 1; }; systemctl() { echo "cloudflared.service loaded active running cloudflared"; }
t_eq cloudflare "$(client_ip_source_for_host)" "a cloudflared service: cloudflare"
systemctl() { return 0; }; docker() { echo "cloudflare/cloudflared:2026.11.0"; }
t_eq cloudflare "$(client_ip_source_for_host)" "a cloudflared container: cloudflare"
unset -f pgrep systemctl docker

t_done
