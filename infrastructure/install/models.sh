# SPDX-License-Identifier: AGPL-3.0-or-later
# Model downloads shared by install.sh and update.sh, so an update fetches models that a new version
# needs. Every step skips what is already on disk, and downloads resume. Sourced after lib.sh and images.sh;
# expects CPU_ONLY (0/1).
# shellcheck shell=bash

# Model downloads leave through the egress proxy (migrate has no other way out), so start it first.
_egress_up() { compose up -d --no-deps --wait egress >/dev/null; }

# The language model for the current mode (gpt-oss-20b on GPU, a Qwen3.5-4B GGUF on CPU).
pull_default_model() {
  local llm=$VIRELO_DATA_DIR/config/llm.env
  if (( CPU_ONLY )); then
    local gguf; gguf=$(kv_get "$llm" VIRELO_LLM_GGUF)
    [[ -f $VIRELO_DATA_DIR/models/${gguf#/models/} ]] && { ok "Language model present: $gguf"; return 0; }
    step "Downloading the CPU language model (ggml-org/Qwen3.5-4B-GGUF, Q4_K_M)"
    ensure_backend_image
    _egress_up && compose run --rm --no-deps migrate virelo-cli models pull ggml-org/Qwen3.5-4B-GGUF --include 'Qwen3.5-4B-Q4_K_M.gguf'
    return 0
  fi
  local path; path=$(kv_get "$llm" VIRELO_LLM_PATH)
  [[ -f $path/config.json || -f $VIRELO_DATA_DIR/models/${path#/models/}/config.json ]] && { ok "Language model present: $path"; return 0; }
  if [[ $path != /models/openai/gpt-oss-20b ]]; then
    warn "Language model $path is not downloaded. Fetch it with: ./infrastructure/install/stack.sh run --rm --no-deps migrate virelo-cli models pull <org/repo>"
    return 0
  fi
  step "Downloading the default language model (openai/gpt-oss-20b, ~14 GB)"
  ensure_backend_image
  _egress_up && compose run --rm --no-deps migrate virelo-cli models pull openai/gpt-oss-20b --exclude 'original/*' --exclude 'metal/*'
}

# Embedding and reranking models for the knowledge base (BAAI/bge-m3 MIT, bge-reranker-v2-m3 Apache-2.0).
pull_support_models() {
  # bge-m3 publishes only PyTorch weights (pytorch_model.bin); the reranker publishes safetensors.
  local spec repo
  for spec in "BAAI/bge-m3|*.safetensors" "BAAI/bge-reranker-v2-m3|*.bin"; do
    repo=${spec%%|*}
    [[ -f $VIRELO_DATA_DIR/models/$repo/.virelo-model.json && -f $VIRELO_DATA_DIR/models/$repo/config.json ]] &&
      ls "$VIRELO_DATA_DIR/models/$repo"/*.{bin,safetensors} >/dev/null 2>&1 && { ok "Model present: $repo"; continue; }
    step "Downloading $repo (~2.3 GB)"
    ensure_backend_image
    _egress_up && compose run --rm --no-deps migrate virelo-cli models pull "$repo" --exclude 'onnx/*' --exclude 'imgs/*' --exclude '*.jpg' --exclude "${spec#*|}"
  done
}

# ------------------------------------------------------------------ media models (GPU only, optional)
# Image/video (ComfyUI) and speech models: ~85 GB and ~16 GB (Kokoro and Whisper ~2 GB, Qwen3-TTS ~13.5 GB
# with the default 1.7B size; VIRELO_QWEN_TTS=0 in virelo.env skips Qwen3-TTS, VIRELO_QWEN_TTS_SIZE=0.6b
# takes ~9.5 GB). Downloaded by the services' own scripts, which
# pin every repository to a tested commit. VIRELO_MEDIA_MODELS in virelo.env: auto (default: yes on GPU
# hosts with enough free disk), 1 (always), 0 (never). A stamp records which version of the scripts ran,
# so an update that pins new media models downloads them, and an unchanged one does nothing.
MEDIA_COMFY_GB=85
MEDIA_SPEECH_GB=16
MEDIA_MARGIN_GB=30   # room left for uploads, databases and backups after the download
MEDIA_SCRIPTS=(services/speech/scripts/pull-models.sh services/comfyui/scripts/pull-models.sh)
MEDIA_REPO_DIRS=(Comfy-Org lightx2v hexgrad mobiuslabsgmbh Qwen)

media_scripts_hash() {
  (cd "$VIRELO_ROOT" && sha256sum "${MEDIA_SCRIPTS[@]}") | sha256sum | cut -c1-16
}

# media_decision CHOICE FREE_GB PRESENT_GB -> "yes" | "no-disk" | "no"   (pure; unit-tested)
media_decision() {
  local choice=$1 free=$2 present=$3 need
  need=$(( MEDIA_COMFY_GB + MEDIA_SPEECH_GB - present )); (( need > 0 )) || need=0
  case $choice in
    0|no|off) echo no ;;
    1|yes|on) (( free >= need + 5 )) && echo yes || echo no-disk ;;
    *) (( free >= need + MEDIA_MARGIN_GB )) && echo yes || echo no-disk ;;
  esac
}

pull_media_models() {
  (( CPU_ONLY )) && return 0   # ComfyUI and the speech service run on GPU hosts only
  local choice stamp want free present d decision
  choice=$(env_get VIRELO_MEDIA_MODELS); choice=${choice:-auto}
  stamp=$VIRELO_DATA_DIR/models/.virelo-media-models
  want=$(media_scripts_hash)
  [[ -f $stamp && $(cat "$stamp") == "$want" ]] && { ok "Media models present (image, video, speech)"; return 0; }
  free=$(df -BG --output=avail "$VIRELO_DATA_DIR/models" | tail -1 | tr -dc 0-9)
  present=0
  for d in "${MEDIA_REPO_DIRS[@]}"; do
    [[ -d $VIRELO_DATA_DIR/models/$d ]] && present=$(( present + $(du -s -BG "$VIRELO_DATA_DIR/models/$d" | cut -f1 | tr -dc 0-9) ))
  done
  decision=$(media_decision "$choice" "${free:-0}" "$present")
  case $decision in
    no) info "Media models skipped (VIRELO_MEDIA_MODELS=$choice). Later: sudo ./install.sh --media-models"; return 0 ;;
    no-disk)
      warn "Not downloading the image/video/speech models (~$(( MEDIA_COMFY_GB + MEDIA_SPEECH_GB )) GB, ${present} GB already present): only ${free} GB free under $VIRELO_DATA_DIR/models. Free up space, then: sudo ./install.sh --media-models"
      return 0 ;;
  esac
  step "Downloading the media models (speech ~${MEDIA_SPEECH_GB} GB, image and video ~${MEDIA_COMFY_GB} GB; resumable)"
  ensure_backend_image
  local image s rc=0
  image=$(backend_image)
  for s in "${MEDIA_SCRIPTS[@]}"; do
    VIRELO_DATA_DIR=$VIRELO_DATA_DIR VIRELO_BACKEND_IMAGE=$image \
      VIRELO_QWEN_TTS=$(env_get VIRELO_QWEN_TTS) VIRELO_QWEN_TTS_SIZE=$(env_get VIRELO_QWEN_TTS_SIZE) \
      bash "$VIRELO_ROOT/$s" || { rc=1; warn "$s failed; re-run the installer to resume"; }
  done
  # Media is optional: a failed download leaves those features unavailable, never a broken install.
  (( rc == 0 )) && { echo "$want" >"$stamp"; ok "Media models downloaded"; }
  return 0
}

# The autocomplete model, when install.sh --autocomplete turned it on (coder.env names it).
pull_autocomplete_model() {
  autocomplete_on || return 0
  local f repo path
  f=$(coder_env_file); repo=$(kv_get "$f" VIRELO_CODER_REPO); path=$(kv_get "$f" VIRELO_CODER_PATH)
  [[ -f $VIRELO_DATA_DIR/models/${path#/models/}/config.json ]] && { ok "Autocomplete model present: $path"; return 0; }
  [[ -n $repo ]] || { warn "Autocomplete model $path is not downloaded and coder.env names no VIRELO_CODER_REPO"; return 0; }
  step "Downloading the autocomplete model ($repo)"
  ensure_backend_image
  _egress_up && compose run --rm --no-deps migrate virelo-cli models pull "$repo"
}

pull_models() {
  pull_default_model
  pull_support_models
  pull_autocomplete_model
  pull_media_models
}
