#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo health check. Read-only: it reports problems and how to fix them, and changes nothing.
#
#   ./doctor.sh            # run as the install user (member of the docker group) or with sudo
#   ./doctor.sh --json     # machine-readable summary
source "$(dirname "$0")/infrastructure/install/lib.sh"
set +e

JSON=0
for a in "$@"; do case $a in --json) JSON=1 ;; -h|--help) sed -n '3,6p' "$0"; exit 0 ;; *) fail "unknown option: $a" ;; esac; done
FAILS=0; WARNS=0; RESULTS=()
pass_() { RESULTS+=("ok|$1|$2");   (( JSON )) || ok "$1: $2"; }
warn_() { RESULTS+=("warn|$1|$2"); WARNS=$((WARNS+1)); (( JSON )) || warn "$1: $2"; }
fail_() { RESULTS+=("fail|$1|$2"); FAILS=$((FAILS+1)); (( JSON )) || printf '    %s✗%s %s: %s\n' "$C_RED" "$C_RESET" "$1" "$2"; }
section() { (( JSON )) || step "$*"; }

section "Host"
. /etc/os-release 2>/dev/null; pass_ os "${PRETTY_NAME:-unknown}"
free_gb=$(df -BG --output=avail "$VIRELO_DATA_DIR" 2>/dev/null | tail -1 | tr -dc 0-9)
if [[ -z $free_gb ]]; then fail_ disk "$VIRELO_DATA_DIR not found: run sudo ./install.sh"
elif (( free_gb < 20 )); then fail_ disk "only ${free_gb} GB free on $VIRELO_DATA_DIR"
elif (( free_gb < 60 )); then warn_ disk "${free_gb} GB free on $VIRELO_DATA_DIR (models and backups need room)"
else pass_ disk "${free_gb} GB free on $VIRELO_DATA_DIR"; fi
mem_gb=$(awk '/MemAvailable/{printf "%d", $2/1048576}' /proc/meminfo)
(( mem_gb >= 4 )) && pass_ memory "${mem_gb} GB available" || warn_ memory "only ${mem_gb} GB available"

section "Docker"
if ! have docker; then fail_ docker "not installed: run sudo ./install.sh"
elif ! docker info >/dev/null 2>&1; then fail_ docker "daemon not reachable (is it running? is $(id -un) in the docker group?)"
else pass_ docker "$(docker version --format '{{.Server.Version}}') / compose $(docker compose version --short 2>/dev/null)"; fi
[[ -r $VIRELO_ENV_FILE ]] && pass_ config "$VIRELO_ENV_FILE" || fail_ config "$VIRELO_ENV_FILE missing or unreadable"

section "GPU"
mode_profiles=$(env_get VIRELO_PROFILES)
if [[ $mode_profiles == *gpu* ]]; then
  if nvidia_driver_loaded; then
    pass_ driver "$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1), $(gpu_count) GPU(s)"
    while IFS=, read -r idx name used total temp; do
      pass_ "gpu$idx" "$name, ${used// /}/${total// /} MiB used, ${temp// /}°C"
    done < <(nvidia-smi --query-gpu=index,name,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits)
    # CDI specs: nvidia-cdi-refresh writes $CDI_RUN_SPEC; without that service install.sh writes $CDI_ETC_SPEC.
    specs=(); for f in "$CDI_RUN_SPEC" "$CDI_ETC_SPEC"; do [[ -f $f ]] && specs+=("$f"); done
    if (( ${#specs[@]} == 0 )); then fail_ cdi "no CDI spec in $CDI_RUN_SPEC or $CDI_ETC_SPEC: $(cdi_fix_hint)"
    elif (( ${#specs[@]} == 2 )) && cdi_refresh_available; then
      warn_ cdi "both $CDI_RUN_SPEC and $CDI_ETC_SPEC exist; $CDI_ETC_SPEC is not refreshed after driver updates (remove it if GPUs go missing)"
    else pass_ cdi "${specs[*]}"; fi
    if docker run --rm --device nvidia.com/gpu=all ubuntu:24.04 nvidia-smi -L >/dev/null 2>&1; then
      pass_ gpu-containers "containers can use the GPUs (CDI)"
    else fail_ gpu-containers "containers cannot see GPUs: $(cdi_fix_hint)"; fi
  else fail_ driver "GPU mode configured but nvidia-smi fails: reboot after a driver install, or re-run sudo ./install.sh"; fi
else pass_ mode "CPU mode (reduced features)"; fi

section "Services"
if docker info >/dev/null 2>&1 && [[ -r $VIRELO_ENV_FILE ]]; then
  mapfile -t rows < <(compose ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}' 2>/dev/null)
  mapfile -t want < <(compose config --services 2>/dev/null)
  # One-shot jobs (schema migrations, the sandbox image) run to completion: exit 0 is their healthy state.
  oneshot='^(migrate|temporal-schema|temporal-namespace|sandbox-image)$'
  for svc in "${want[@]}"; do
    row=$(printf '%s\n' "${rows[@]}" | grep "^$svc|" | head -1)
    state=$(cut -d'|' -f2 <<<"$row"); health=$(cut -d'|' -f3 <<<"$row"); code=$(cut -d'|' -f4 <<<"$row")
    if [[ $svc =~ $oneshot ]]; then
      if [[ -z $row ]]; then warn_ "$svc" "has not run yet: ./infrastructure/install/stack.sh up"
      elif [[ $state == exited && $code == 0 ]]; then pass_ "$svc" "completed"
      elif [[ $state == running ]]; then pass_ "$svc" "running"
      else fail_ "$svc" "$state (exit code ${code:-?}): ./infrastructure/install/stack.sh logs --tail 50 $svc"; fi
      continue
    fi
    if [[ -z $row ]]; then fail_ "$svc" "not created: ./infrastructure/install/stack.sh up"
    elif [[ $state != running ]]; then fail_ "$svc" "$state: ./infrastructure/install/stack.sh logs --tail 50 $svc"
    elif [[ $health == unhealthy ]]; then fail_ "$svc" "unhealthy: ./infrastructure/install/stack.sh logs --tail 50 $svc"
    elif [[ $health == starting ]]; then warn_ "$svc" "starting"
    else pass_ "$svc" "running${health:+ ($health)}"; fi
  done
fi
if docker info >/dev/null 2>&1 && [[ -r $VIRELO_ENV_FILE ]]; then
  leftovers=$(inactive_profile_services | while read -r svc; do
    docker ps -q --filter label=com.docker.compose.project=virelo --filter "label=com.docker.compose.service=$svc" | grep -q . && echo "$svc"
  done | tr '\n' ' ')
  [[ -z ${leftovers// } ]] || warn_ profile "containers of the inactive profile still running: ${leftovers% }(sudo ./infrastructure/install/stack.sh up removes them)"
fi
if have systemctl && [[ -f /etc/systemd/system/virelo.service ]]; then
  [[ $(systemctl is-enabled virelo 2>/dev/null) == enabled ]] && pass_ boot "virelo.service enabled" \
    || warn_ boot "virelo.service not enabled: sudo systemctl enable virelo"
else warn_ boot "no systemd unit: Virelo will not start at boot (run sudo ./install.sh)"; fi

section "Endpoints"
port=$(env_get VIRELO_HTTP_PORT); port=${port:-8080}
ready=$(curl -s --noproxy '*' --max-time 10 "http://127.0.0.1:$port/api/health/ready")
if [[ $ready == *'"ready"'* ]]; then pass_ api "ready"
else fail_ api "not ready: ${ready:-no answer on 127.0.0.1:$port}"; fi
code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:$port/login")
[[ $code == 200 ]] && pass_ web "login page 200" || fail_ web "login page returned $code"
code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 10 -H 'Accept: application/json' "http://127.0.0.1:$port/admin")
[[ $code == 401 ]] && pass_ admin-gate "/admin refuses anonymous requests" || fail_ admin-gate "/admin returned $code to an anonymous request (expected 401)"
llm=$(compose exec -T api python -c "import httpx,os;print(httpx.get(os.environ['VIRELO_LLM_BASE_URL'].rstrip('/')+'/models',timeout=10).json()['data'][0]['id'])" 2>/dev/null)
[[ -n $llm ]] && pass_ llm "serving $llm" || fail_ llm "language model not answering: ./infrastructure/install/stack.sh logs --tail 80 llm"
public=$(env_get VIRELO_PUBLIC_URL)
if [[ $public == https://* ]]; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$public/api/health/live")
  [[ $code == 200 ]] && pass_ public-url "$public reachable" \
    || warn_ public-url "$public/api/health/live returned $code (check the tunnel / reverse proxy and DNS)"
fi

section "Security and backups"
# Client addresses: CF-Connecting-IP is only trustworthy when every request comes through a Cloudflare tunnel.
ipsrc=$(env_get VIRELO_CLIENT_IP_SOURCE); ipsrc=${ipsrc:-cloudflare}
if cloudflared_running; then
  [[ $ipsrc == direct ]] \
    && warn_ client-ip "VIRELO_CLIENT_IP_SOURCE=direct behind a Cloudflare tunnel: every visitor gets the tunnel's address; use cloudflare (docs/cloudflare-tunnel.md#client-ip)" \
    || pass_ client-ip "source: $ipsrc (Cloudflare tunnel running)"
elif [[ $ipsrc == cloudflare ]]; then
  warn_ client-ip "VIRELO_CLIENT_IP_SOURCE=cloudflare but no cloudflared runs here: clients can forge CF-Connecting-IP to dodge per-IP limits; set x-forwarded-for (docs/cloudflare-tunnel.md#client-ip)"
else
  pass_ client-ip "source: $ipsrc"
fi
# Egress: the api has no route out except the egress proxy. A direct connection must fail; through the proxy,
# an infrastructure host must work and an arbitrary one must be refused.
if docker info >/dev/null 2>&1 && [[ -r $VIRELO_ENV_FILE ]]; then
  eg=$(compose exec -T api python - 2>/dev/null <<'PY'
import socket, urllib.request
r = []
try:
    socket.create_connection(("1.1.1.1", 443), timeout=4).close(); r.append("direct-open")
except OSError:
    r.append("direct-blocked")
for host, ok in (("huggingface.co", "infra-ok"), ("example.com", "other-open")):
    try:
        urllib.request.urlopen(f"https://{host}/", timeout=10); r.append(ok)
    except urllib.error.HTTPError:
        r.append(ok)
    except Exception:
        r.append(ok.replace("-ok", "-fail").replace("-open", "-refused"))
print(" ".join(r))
PY
)
  case $eg in
    "direct-blocked infra-ok other-refused") pass_ egress "api: no direct route out; proxy allows infrastructure hosts only" ;;
    "") warn_ egress "could not run the egress check in the api container" ;;
    *direct-open*) fail_ egress "the api can connect to the internet directly (expected only through the egress proxy): $eg" ;;
    *) warn_ egress "unexpected egress result: $eg (./infrastructure/install/stack.sh logs --tail 50 egress)" ;;
  esac
fi
if [[ -r $VIRELO_SECRETS_DIR ]] || [[ $EUID -eq 0 ]]; then
  perm=$(stat -c '%a %U:%G' "$VIRELO_SECRETS_DIR" 2>/dev/null)
  [[ $perm == "750 root:"* ]] && pass_ secrets "$VIRELO_SECRETS_DIR $perm" || warn_ secrets "$VIRELO_SECRETS_DIR is $perm (expected 750 root:10001)"
else pass_ secrets "$VIRELO_SECRETS_DIR not readable by $(id -un) (good)"; fi
[[ $(env_get VIRELO_SIGNUP_MODE) == open ]] && warn_ signup "open sign-up: anyone can create an account" || pass_ signup "mode: $(env_get VIRELO_SIGNUP_MODE)"
stamp=$VIRELO_DATA_DIR/backups/last-success
if [[ -f $stamp ]]; then
  age=$(( ($(date +%s) - $(stat -c %Y "$stamp")) / 3600 ))
  (( age <= 36 )) && pass_ backup "last successful backup ${age}h ago" || warn_ backup "last successful backup ${age}h ago"
else warn_ backup "no backup yet: sudo ./backup.sh (and sudo ./backup.sh --install-timer)"; fi
vstamp=$VIRELO_DATA_DIR/backups/last-verify-success
if [[ -f $vstamp ]]; then
  age=$(( ($(date +%s) - $(stat -c %Y "$vstamp")) / 86400 ))
  (( age <= 8 )) && pass_ restore-test "last restore test ${age} day(s) ago" || warn_ restore-test "last restore test ${age} days ago: sudo ./backup.sh --verify-scheduled, journalctl -u virelo-backup-verify"
elif [[ -f $stamp ]]; then
  warn_ restore-test "no weekly restore test has run yet: sudo ./backup.sh --install-timer (adds it), or sudo ./backup.sh --verify-scheduled"
fi
# Off-site copy (backup.sh --offsite-setup). Configured: it must be recent. Not configured: a reminder only.
# The configuration is in the secrets directory, which only root can read; without root, a successful copy's
# stamp (readable by everyone) still shows that it is configured.
ostamp=$VIRELO_DATA_DIR/backups/last-offsite-success
if [[ -s $VIRELO_SECRETS_DIR/backup-offsite.env || -f $ostamp ]]; then
  if [[ -f $ostamp ]]; then
    age=$(( ($(date +%s) - $(stat -c %Y "$ostamp")) / 3600 ))
    (( age <= 36 )) && pass_ offsite "last off-site copy ${age}h ago" || warn_ offsite "last off-site copy ${age}h ago: sudo ./backup.sh to retry, journalctl -u virelo-backup"
  else warn_ offsite "off-site repository configured but no copy has succeeded yet: sudo ./backup.sh"; fi
elif [[ -f $stamp && ! -r $VIRELO_SECRETS_DIR ]]; then
  warn_ offsite "cannot tell whether an off-site copy is configured without root: sudo ./doctor.sh"
elif [[ -f $stamp ]]; then
  warn_ offsite "backups are on this machine only: sudo ./backup.sh --offsite-setup <repo> (docs/BACKUP_AND_RESTORE.md)"
fi
# Point-in-time recovery (backup.sh base backups + continuous WAL archiving). Checked inside the container:
# the archive directory is readable only by the database user.
if [[ $(env_get VIRELO_PITR) == false ]]; then
  pass_ pitr "point-in-time recovery turned off (VIRELO_PITR=false)"
elif compose exec -T postgres test -e /pitr/enabled 2>/dev/null; then
  IFS='|' read -r arch_age arch_failing < <(compose exec -T postgres psql -U virelo -d postgres -XAtF'|' -c \
    "select coalesce(extract(epoch from now() - last_archived_time)::int, -1),
            coalesce(last_failed_time > coalesce(last_archived_time, 'epoch'), false) from pg_stat_archiver" 2>/dev/null)
  newest=$(compose exec -T postgres sh -c 'ls -1 /pitr/base | grep -v partial | sort | tail -n 1' 2>/dev/null)
  if [[ $arch_failing == t ]]; then
    fail_ pitr "WAL archiving is failing, so recent changes cannot be recovered: compose logs postgres | grep archive"
  elif [[ -z $arch_age || $arch_age == -1 || $arch_age -gt 1800 ]]; then
    warn_ pitr "no WAL archived in the last 30 minutes (last: ${arch_age:-?}s ago)"
  elif [[ -z $newest ]]; then
    warn_ pitr "no base backup yet: sudo ./backup.sh"
  else
    base_age=$(( ($(date -u +%s) - $(date -u -d "${newest:0:4}-${newest:4:2}-${newest:6:2} ${newest:9:2}:${newest:11:2}:${newest:13:2}" +%s)) / 3600 ))
    if (( base_age > 36 )); then
      warn_ pitr "newest base backup is ${base_age}h old: sudo ./backup.sh (the WAL archive grows until the next one)"
    else
      pass_ pitr "WAL archived ${arch_age}s ago, newest base backup ${base_age}h ago (sudo ./restore.sh --pitr-list)"
    fi
  fi
elif [[ -f $stamp ]]; then
  warn_ pitr "point-in-time recovery starts with the next backup: sudo ./backup.sh"
fi

if (( JSON )); then
  printf '{"failures":%d,"warnings":%d,"checks":[' "$FAILS" "$WARNS"
  # JSON strings without jq (doctor must work, and print valid JSON, when jq is missing). Details can span
  # lines (an HTTP error body): split the record on its first two '|' only and keep the rest whole.
  json_str() {
    local v=$1
    v=${v//\\/\\\\}; v=${v//\"/\\\"}; v=${v//$'\n'/\\n}; v=${v//$'\t'/\\t}; v=${v//$'\r'/\\r}
    printf '"%s"' "$(printf '%s' "$v" | tr -d '\000-\010\013\014\016-\037')"
  }
  sep=""; for r in "${RESULTS[@]}"; do
    st=${r%%|*}; rest=${r#*|}; name=${rest%%|*}; msg=${rest#*|}
    printf '%s{"status":%s,"check":%s,"detail":%s}' "$sep" "$(json_str "$st")" "$(json_str "$name")" "$(json_str "$msg")"; sep=,
  done; printf ']}\n'
else
  step "Summary"
  (( FAILS == 0 )) && ok "No failures ($WARNS warning(s))" || info "${C_RED}$FAILS failure(s)${C_RESET}, $WARNS warning(s)"
fi
exit $(( FAILS > 0 ))
