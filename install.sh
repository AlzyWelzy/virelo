#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo installer: prepares a Linux host and starts the Virelo stack.
#
#   sudo ./install.sh                          # interactive defaults
#   sudo ./install.sh --install-nvidia-driver  # also install an NVIDIA driver if none is present
#   sudo ./install.sh --host-only              # only prepare the host (Docker, GPU runtime, gVisor)
#   sudo ./install.sh --use-release 1.2.3      # run signed release images instead of building them
#
# Safe to re-run: every step checks before it changes anything.

source "$(dirname "$0")/infrastructure/install/lib.sh"
source "$VIRELO_ROOT/infrastructure/install/gpu.sh"
source "$VIRELO_ROOT/infrastructure/install/images.sh"
source "$VIRELO_ROOT/infrastructure/install/models.sh"

INSTALL_DRIVER=0
DRIVER_PACKAGE=""
HOST_ONLY=0
CPU_ONLY=0
SKIP_STACK=0
PUBLIC_URL=""
ADMIN_EMAIL=""
HF_TOKEN_FILE=""
FORCE_GPU=0
RELEASE=""
FROM_SOURCE=0
MEDIA_MODELS=""
AUTOCOMPLETE=""

usage() {
  cat <<EOF
Usage: sudo ./install.sh [options]

  --public-url URL           URL people use to reach Virelo (default: http://localhost:8080)
  --admin-email EMAIL        Create (or keep) this initial administrator
  --hf-token-file FILE       Store a Hugging Face token (read once, then FILE may be deleted)
  --install-nvidia-driver    Install an NVIDIA driver when a GPU is present and no driver is installed.
                             An existing driver is never replaced. Requires a reboot afterwards.
  --driver-package NAME      Driver package to use (default: newest *-server-open offered by the OS)
  --cpu-only                 Do not use GPUs even if present (reduced features). Remembered for later
                             runs and for update.sh; undo with --gpu
  --gpu                      Use the GPUs again after an install with --cpu-only
  --use-release VERSION      Run the signed release images of VERSION (e.g. 1.2.3) instead of building
                             Virelo's images here; their cosign signatures are verified first. Remembered.
  --build-from-source        Build the images from this checkout again (undoes --use-release)
  --autocomplete             Run a small code model for inline completion in editors on the second GPU, next to
                             the media services (two GPUs needed; docs/FIM_AUTOCOMPLETE.md). Remembered; undo with
                             --no-autocomplete
  --no-autocomplete          Stop and remove the autocomplete model
  --media-models             Download the image, video and speech models (~101 GB) even if disk is tight
  --no-media-models          Never download them (default: only on GPU hosts with enough free disk)
  --host-only                Prepare the host only; do not start Virelo
  --skip-stack               Prepare host and config; do not start containers
  -y, --yes                  Do not ask for confirmation
  -h, --help                 Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case $1 in
    --public-url) PUBLIC_URL=$(opt_value "$@"); shift 2 ;;
    --admin-email) ADMIN_EMAIL=$(opt_value "$@"); shift 2 ;;
    --hf-token-file) HF_TOKEN_FILE=$(opt_value "$@"); shift 2 ;;
    --install-nvidia-driver) INSTALL_DRIVER=1; shift ;;
    --driver-package) DRIVER_PACKAGE=$(opt_value "$@"); shift 2 ;;
    --cpu-only) CPU_ONLY=1; shift ;;
    --gpu) FORCE_GPU=1; shift ;;
    --use-release) RELEASE=$(opt_value "$@"); shift 2 ;;
    --build-from-source) FROM_SOURCE=1; shift ;;
    --autocomplete) AUTOCOMPLETE=1; shift ;;
    --no-autocomplete) AUTOCOMPLETE=0; shift ;;
    --media-models) MEDIA_MODELS=1; shift ;;
    --no-media-models) MEDIA_MODELS=0; shift ;;
    --host-only) HOST_ONLY=1; shift ;;
    --skip-stack) SKIP_STACK=1; shift ;;
    -y|--yes) shift ;;  # accepted for scripted installs; the installer has no prompts
    -h|--help) usage; exit 0 ;;
    *) usage; fail "unknown option: $1" ;;
  esac
done
[[ -z $PUBLIC_URL || $PUBLIC_URL =~ ^https?://[^/[:space:]]+ ]] || fail "--public-url must start with https:// (or http://)"
[[ -z $ADMIN_EMAIL || $ADMIN_EMAIL =~ ^[^@[:space:]]+@[^@[:space:]]+$ ]] || fail "--admin-email must be an email address"

require_root
USER_NAME=$(target_user)
(( CPU_ONLY && FORCE_GPU )) && fail "--cpu-only and --gpu contradict each other"
[[ -n $RELEASE ]] && (( FROM_SOURCE )) && fail "--use-release and --build-from-source contradict each other"
[[ -n $RELEASE ]] && RELEASE=$(normalize_version "$RELEASE")
# --cpu-only is remembered in virelo.env (VIRELO_CPU_ONLY=1), so a re-run or update.sh, which runs this
# script without the original flags, keeps CPU mode on a machine that has a GPU.
if (( CPU_ONLY )); then FORCED_CPU=1
elif (( ! FORCE_GPU )) && [[ $(env_get VIRELO_CPU_ONLY) == 1 ]]; then CPU_ONLY=1; FORCED_CPU=1
else FORCED_CPU=0; fi

# ---------------------------------------------------------------------------
preflight() {
  step "Checking this machine"
  [[ $(uname -s) == Linux ]] || fail "Virelo installs on Linux only."
  [[ $(uname -m) == x86_64 ]] || warn "Architecture $(uname -m) is untested; x86_64 is supported."
  case $(os_id) in
    ubuntu|debian) ok "OS: $(. /etc/os-release; echo "$PRETTY_NAME")" ;;
    *) fail "Supported: Ubuntu and Debian. Found $(os_id)." ;;
  esac
  local mem_gb disk_gb
  mem_gb=$(awk '/MemTotal/{printf "%d", $2/1048576}' /proc/meminfo)
  mkdir -p "$VIRELO_DATA_DIR"
  disk_gb=$(df -BG --output=avail "$VIRELO_DATA_DIR" | tail -1 | tr -dc 0-9)
  info "CPU: $(nproc) cores · RAM: ${mem_gb} GB · free disk at $VIRELO_DATA_DIR: ${disk_gb} GB"
  (( mem_gb >= 15 )) || warn "Less than 16 GB RAM: only CPU mode with small models will work."
  (( disk_gb >= 60 )) || warn "Less than 60 GB free: models will not fit."
  apt_get update -q >/dev/null
  apt_install ca-certificates curl gnupg jq git pciutils openssl rsync coreutils tar restic
  if (( FORCED_CPU )); then info "CPU mode chosen with --cpu-only (use --gpu to switch back)"
  elif nvidia_gpu_present; then ok "NVIDIA GPU hardware detected"; else info "No NVIDIA GPU detected: CPU mode"; CPU_ONLY=1; fi
}

# ---------------------------------------------------------------------------
install_docker() {
  step "Docker"
  if have docker && docker compose version >/dev/null 2>&1; then
    ok "Docker $(docker version -f '{{.Server.Version}}' 2>/dev/null) with Compose $(docker compose version --short) already installed"
  else
    local id codename; id=$(os_id); codename=$(os_codename)
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/$id/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    if curl -fsI "https://download.docker.com/linux/$id/dists/$codename/Release" >/dev/null; then
      echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$id $codename stable" \
        >/etc/apt/sources.list.d/docker.list
      apt_get update -q >/dev/null
      apt_install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
      ok "Installed Docker CE from Docker's repository"
    else
      rm -f /etc/apt/sources.list.d/docker.list
      apt_install docker.io docker-compose-v2 docker-buildx
      ok "Docker's repository has no $codename release; installed the distribution's docker.io"
    fi
  fi
  # Log rotation and live-restore so containers keep running across daemon restarts.
  local daemon=/etc/docker/daemon.json
  [[ -f $daemon ]] || echo '{}' >$daemon
  local merged
  merged=$(jq '. + {"log-driver":"json-file","log-opts":{"max-size":"20m","max-file":"5"},"live-restore":true}' $daemon)
  if [[ "$merged" != "$(jq . $daemon)" ]]; then echo "$merged" >$daemon; systemctl restart docker; fi
  systemctl enable --now docker >/dev/null 2>&1
  if ! id -nG "$USER_NAME" | grep -qw docker; then
    usermod -aG docker "$USER_NAME"
    warn "Added $USER_NAME to the docker group (log out and back in to use docker without sudo). This is root-equivalent access."
  fi
}

# ---------------------------------------------------------------------------
install_nvidia_driver() {
  (( CPU_ONLY == 0 )) || return 0
  step "NVIDIA driver"
  if nvidia_driver_loaded; then
    ok "Driver $(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1) loaded; $(gpu_count) GPU(s). Not changing it."
    return 0
  fi
  if dpkg -l 'nvidia-driver-*' 2>/dev/null | grep -q '^ii'; then
    fail "An NVIDIA driver package is installed but not loaded. Reboot, or fix it yourself; Virelo never replaces an existing driver."
  fi
  if (( INSTALL_DRIVER == 0 )); then
    warn "No NVIDIA driver installed. Re-run with --install-nvidia-driver to install one, or use --cpu-only."
    fail "GPU found but no driver."
  fi
  [[ $(os_id) == ubuntu ]] || fail "Automatic driver install is supported on Ubuntu only. Install the driver yourself, then re-run."
  apt_install ubuntu-drivers-common "linux-headers-$(uname -r)" dkms
  if [[ -z $DRIVER_PACKAGE ]]; then
    DRIVER_PACKAGE=$(apt-cache search --names-only '^nvidia-driver-[0-9]+-server-open$' | awk '{print $1}' | sort -V | tail -1)
    [[ -n $DRIVER_PACKAGE ]] || fail "No nvidia-driver-*-server-open package found."
  fi
  info "Installing $DRIVER_PACKAGE (and the matching nvidia-utils). This takes a few minutes."
  local ver=${DRIVER_PACKAGE#nvidia-driver-}; ver=${ver%%-*}
  apt_install "$DRIVER_PACKAGE" "nvidia-utils-$ver-server" || apt_install "$DRIVER_PACKAGE"
  ok "Installed $DRIVER_PACKAGE"
  echo
  warn "A reboot is required to load the driver. After rebooting, run the same install command again."
  touch "$VIRELO_DATA_DIR/.reboot-required-for-nvidia"
  exit 3
}

# ---------------------------------------------------------------------------
install_nvidia_container_toolkit() {
  (( CPU_ONLY == 0 )) || return 0
  step "NVIDIA Container Toolkit"
  rm -f "$VIRELO_DATA_DIR/.reboot-required-for-nvidia"
  if ! have nvidia-ctk; then
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
      | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
    curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
      | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
      >/etc/apt/sources.list.d/nvidia-container-toolkit.list
    apt_get update -q >/dev/null
    apt_install nvidia-container-toolkit
  fi
  # GPUs are handed to containers through CDI (Container Device Interface), NVIDIA's current method.
  # The toolkit's nvidia-cdi-refresh service regenerates $CDI_RUN_SPEC at boot and on driver changes;
  # older toolkits have no such service, so the spec is written to $CDI_ETC_SPEC, which survives reboots.
  if cdi_refresh_available; then
    systemctl enable --now nvidia-cdi-refresh.path >/dev/null 2>&1 || true
    systemctl start nvidia-cdi-refresh.service >/dev/null 2>&1 || true
  fi
  if ! docker info 2>/dev/null | grep -q 'cdi: nvidia.com/gpu=all'; then
    local spec=$CDI_ETC_SPEC
    cdi_refresh_available && spec=$CDI_RUN_SPEC
    mkdir -p "$(dirname "$spec")" && nvidia-ctk cdi generate --output="$spec" >/dev/null 2>&1
    systemctl restart docker
  fi
  if cdi_refresh_available && [[ -f $CDI_ETC_SPEC && -f $CDI_RUN_SPEC ]]; then
    warn "Both $CDI_ETC_SPEC and $CDI_RUN_SPEC exist; the first is not refreshed after driver updates. Remove it if GPUs disappear after a driver update."
  fi
  ok "nvidia-container-toolkit $(nvidia-ctk --version | head -1 | awk '{print $NF}')"
  info "Testing GPU access from a container…"
  if docker run --rm --device nvidia.com/gpu=all ubuntu:24.04 nvidia-smi -L >/tmp/virelo-gpu-test 2>&1; then
    ok "Containers see: $(tr '\n' ';' </tmp/virelo-gpu-test)"
  else
    cat /tmp/virelo-gpu-test >&2; fail "Containers cannot reach the GPU."
  fi
}

# ---------------------------------------------------------------------------
install_gvisor() {
  step "gVisor sandbox runtime"
  if ! have runsc; then
    curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor --yes -o /usr/share/keyrings/gvisor-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" \
      >/etc/apt/sources.list.d/gvisor.list
    apt_get update -q >/dev/null
    apt_install runsc
  fi
  if ! docker info 2>/dev/null | grep -q runsc; then
    runsc install >/dev/null
    systemctl restart docker
  fi
  if docker run --rm --runtime=runsc alpine:3 true >/dev/null 2>&1; then ok "runsc $(runsc --version | head -1 | awk '{print $NF}') works"
  else warn "gVisor installed but a test container failed; code sandboxes will be disabled."; fi
}

# ---------------------------------------------------------------------------
prepare_data_dirs() {
  step "Data directories and configuration"
  local d
  for d in config secrets models data objects backups logs; do mkdir -p "$VIRELO_DATA_DIR/$d"; done
  # Secrets: root-owned, readable only by the app containers' group (GID 10001).
  chown root:10001 "$VIRELO_SECRETS_DIR"; chmod 750 "$VIRELO_SECRETS_DIR"
  chown "$USER_NAME":"$USER_NAME" "$VIRELO_DATA_DIR/backups" "$VIRELO_DATA_DIR/logs"
  # Service data directories, owned by the UID each upstream image runs as.
  local svc uid
  for svc in prometheus:65534 loki:10001 grafana:472 tempo:10001; do
    uid=${svc#*:}; mkdir -p "$VIRELO_DATA_DIR/data/${svc%%:*}"; chown -R "$uid:$uid" "$VIRELO_DATA_DIR/data/${svc%%:*}"
  done
  touch "$VIRELO_ENV_FILE"; chown root:docker "$VIRELO_ENV_FILE"; chmod 640 "$VIRELO_ENV_FILE"  # docker group is root-equivalent anyway

  [[ -f $VIRELO_SECRETS_DIR/master.key ]] || { head -c 32 /dev/urandom | base64 >"$VIRELO_SECRETS_DIR/master.key"; ok "Generated master encryption key"; }
  chown root:10001 "$VIRELO_SECRETS_DIR/master.key"; chmod 640 "$VIRELO_SECRETS_DIR/master.key"

  if [[ -n $HF_TOKEN_FILE ]]; then
    install -m 640 -o root -g 10001 "$HF_TOKEN_FILE" "$VIRELO_SECRETS_DIR/hf_token"; ok "Stored Hugging Face token"
  fi
  [[ -f $VIRELO_SECRETS_DIR/hf_token ]] || install -m 640 -o root -g 10001 /dev/null "$VIRELO_SECRETS_DIR/hf_token"
  # Model files are written by the app containers (UID 10001) and read by inference containers.
  chown 10001:10001 "$VIRELO_DATA_DIR/models"
  # Code projects: written by sandboxd and the sandboxes (both UID 10001), bind-mounted one project per sandbox.
  mkdir -p "$VIRELO_DATA_DIR/projects"; chown 10001:10001 "$VIRELO_DATA_DIR/projects"; chmod 750 "$VIRELO_DATA_DIR/projects"
  # Shared secret between the API/worker and sandboxd (defence in depth on top of the internal network).
  [[ -s $VIRELO_SECRETS_DIR/sandboxd.token ]] || { random_secret 40 48 >"$VIRELO_SECRETS_DIR/sandboxd.token"; ok "Generated sandboxd token"; }
  chown root:10001 "$VIRELO_SECRETS_DIR/sandboxd.token"; chmod 640 "$VIRELO_SECRETS_DIR/sandboxd.token"

  env_default VIRELO_DATA_DIR "$VIRELO_DATA_DIR"
  env_default VIRELO_PUBLIC_URL "${PUBLIC_URL:-http://localhost:8080}"
  [[ -z $PUBLIC_URL ]] || env_set VIRELO_PUBLIC_URL "$PUBLIC_URL"
  env_default VIRELO_HTTP_PORT 8080
  env_default POSTGRES_PASSWORD "$(random_secret)"
  env_default VIRELO_DB_APP_PASSWORD "$(random_secret)"
  env_default VIRELO_SESSION_SECRET "$(random_secret 48 64)"
  env_default SEAWEEDFS_ACCESS_KEY "virelo"
  env_default SEAWEEDFS_SECRET_KEY "$(random_secret)"
  env_default GRAFANA_ADMIN_PASSWORD "$(random_secret 18 24)"
  # Shared secret between the worker and the recovery controller (docs/OPERATIONS_AUTOMATION.md).
  env_default VIRELO_RECOVERY_TOKEN "$(random_secret 48 64)"
  # Group of the Docker socket: the recovery controller's restart-only proxy runs as an unprivileged user in it.
  if [[ -S /var/run/docker.sock ]]; then env_set VIRELO_DOCKER_GID "$(stat -c %g /var/run/docker.sock)"; fi
  env_default VIRELO_SIGNUP_MODE approval
  # Where visitors' addresses come from (rate limits, audit log); kept if changed by hand.
  auto_set "$VIRELO_ENV_FILE" VIRELO_CLIENT_IP_SOURCE "$(client_ip_source_for_host)"
  env_set VIRELO_CPU_ONLY "$FORCED_CPU"
  if (( CPU_ONLY )); then env_set VIRELO_PROFILES cpu; env_set VIRELO_GPU_COUNT 0
  else env_set VIRELO_PROFILES gpu; env_set VIRELO_GPU_COUNT "$(gpu_count)"; fi
  [[ -z $AUTOCOMPLETE ]] || env_set VIRELO_AUTOCOMPLETE "$AUTOCOMPLETE"
  apply_autocomplete $(( ! CPU_ONLY ))
  [[ -z $MEDIA_MODELS ]] || env_set VIRELO_MEDIA_MODELS "$MEDIA_MODELS"
  env_default VIRELO_MEDIA_MODELS auto
  # Images: signed release images (--use-release) or local builds.
  if [[ -n $RELEASE ]]; then use_release "$RELEASE"; ok "Using the signed Virelo $RELEASE release images"
  elif (( FROM_SOURCE )); then env_set VIRELO_IMAGE_TAG ""; fi
  [[ -z $ADMIN_EMAIL ]] || env_set VIRELO_INITIAL_ADMIN_EMAIL "$ADMIN_EMAIL"
  # Object storage credentials (SeaweedFS S3 gateway, internal only).
  local s3=$VIRELO_DATA_DIR/config/seaweedfs-s3.json
  if [[ ! -f $s3 ]]; then
    jq -n --arg a "$(env_get SEAWEEDFS_ACCESS_KEY)" --arg s "$(env_get SEAWEEDFS_SECRET_KEY)" \
      '{identities:[{name:"virelo",credentials:[{accessKey:$a,secretKey:$s}],actions:["Admin","Read","Write","List","Tagging"]}]}' >"$s3"
    chmod 644 "$s3"
  fi
  # Language model selection (edit, then: ./infrastructure/install/stack.sh up -d llm).
  local llm=$VIRELO_DATA_DIR/config/llm.env
  # Switching between CPU and GPU mode: the other mode's llm.env is kept aside, not reused.
  local mode=gpu key=VIRELO_LLM_PATH; (( CPU_ONLY )) && { mode=cpu; key=VIRELO_LLM_GGUF; }
  if [[ -f $llm ]] && ! grep -qE "^$key=" "$llm"; then
    local aside; aside="$llm.$([[ $mode == cpu ]] && echo gpu || echo cpu).bak"
    mv "$llm" "$aside"
    info "llm.env was for the other mode; kept it as $aside"
  fi
  # Back to a mode used before: its llm.env (model, context, threads) comes back instead of a fresh default.
  if [[ ! -f $llm && -f $llm.$mode.bak ]] && grep -qE "^$key=" "$llm.$mode.bak"; then
    mv "$llm.$mode.bak" "$llm"
    info "Using the $mode-mode llm.env kept from before ($llm.$mode.bak)"
  fi
  if [[ ! -f $llm ]]; then
    if (( CPU_ONLY )); then
      cat >"$llm" <<'LLM'
# CPU mode: a small GGUF model served by llama.cpp
VIRELO_LLM_GGUF=/models/ggml-org/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf
VIRELO_LLM_MAX_LEN=8192
# Thinking off: on a CPU it makes short answers take a minute or more and can use up the whole reply budget.
# Remove this line for more careful (much slower) answers, e.g. arithmetic.
VIRELO_LLM_ARGS="--reasoning off"
LLM
    else
      llm_env_gpu_default "$(gpu_count)" "$(gpu_total_mib 0)" >"$llm"
      grep -q -- --enforce-eager "$llm" && info "One GPU of this size: the language model gets 16k context so the media services fit next to it (docs/GPU_SETUP.md#one-gpu)"
    fi
    chmod 644 "$llm"
  fi
  # Recomputed on every run, because GPUs can be added or removed: which GPU the media services use, the
  # embeddings image for its architecture, and the language model's share of a GPU it does not have alone.
  if (( CPU_ONLY )); then apply_cpu_settings; else apply_gpu_settings "$llm"; fi
  ok "Configuration: $VIRELO_ENV_FILE"
}

# ---------------------------------------------------------------------------
start_stack() {
  step "Starting Virelo"
  [[ -f $VIRELO_ROOT/compose.yaml ]] || fail "compose.yaml missing in $VIRELO_ROOT"
  remove_inactive_profile_containers
  stack_up 900 || { compose ps; fail "Some services did not become healthy. Run ./doctor.sh"; }
  write_file 644 /etc/systemd/system/virelo.service <<EOF
[Unit]
Description=Virelo AI stack
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$VIRELO_ROOT
Environment="VIRELO_DATA_DIR=$VIRELO_DATA_DIR"
ExecStart=$VIRELO_ROOT/infrastructure/install/stack.sh up
ExecStop=$VIRELO_ROOT/infrastructure/install/stack.sh down
TimeoutStartSec=1200

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable virelo.service >/dev/null 2>&1
  ok "virelo.service enabled: Virelo starts at boot"
}

enable_backups() {
  step "Backups"
  if [[ -f /etc/systemd/system/virelo-backup.timer && -f /etc/systemd/system/virelo-backup-verify.timer ]]; then
    ok "Daily backup and weekly restore test timers already enabled"; return 0
  fi
  "$VIRELO_ROOT/backup.sh" --install-timer
}

create_admin() {
  local email; email=$(env_get VIRELO_INITIAL_ADMIN_EMAIL)
  [[ -n $email ]] || { warn "No --admin-email given; create one later with: ./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email you@example.com"; return 0; }
  step "Initial administrator"
  compose exec -T api virelo-cli admin ensure --email "$email"
}

# ---------------------------------------------------------------------------
preflight
install_docker
install_nvidia_driver
install_nvidia_container_toolkit
install_gvisor
prepare_data_dirs
if (( HOST_ONLY )); then step "Host is ready"; exit 0; fi
(( SKIP_STACK )) && { step "Configuration ready; stack not started (--skip-stack)"; exit 0; }
prepare_images --pull-base
pull_models
start_stack
enable_backups
create_admin
step "Virelo is running"
info "Open: $(env_get VIRELO_PUBLIC_URL)"
info "Health check: ./doctor.sh"
