# SPDX-License-Identifier: AGPL-3.0-or-later
# GPU-dependent settings the installer derives from the hardware: which text-embeddings-inference image
# fits the GPU, and how the language model shares VRAM with the other GPU services.
# Sourced by install.sh after lib.sh. The pure functions (tei_*_tag, vram_plan) are unit-tested in
# infrastructure/tests/scripts/.
# shellcheck shell=bash

# text-embeddings-inference publishes one image per GPU architecture (README, "Docker images"):
# turing (7.5, experimental), plain (Ampere 8.0), 86 (Ampere 8.6), 89 (Ada 8.9), hopper (9.0),
# 100 / 120 / 121 (Blackwell, experimental), and cuda- (all architectures, larger) as the fallback.
TEI_VERSION=1.10.0

tei_gpu_tag() { # tei_gpu_tag COMPUTE_CAPABILITY [ARCH] -> image tag; returns 1 when using the fallback
  local cc=${1//[[:space:]]/} arch=${2:-x86_64}
  if [[ $arch != x86_64 ]]; then
    # Only the GB10 image is published for arm64; the generic CUDA image covers the rest.
    [[ $cc == 12.1 ]] && { echo "121-$TEI_VERSION"; return 0; }
    echo "cuda-$TEI_VERSION"; return 1
  fi
  case $cc in
    7.5) echo "turing-$TEI_VERSION" ;;
    8.0) echo "$TEI_VERSION" ;;
    8.6|8.7) echo "86-$TEI_VERSION" ;;
    8.9) echo "89-$TEI_VERSION" ;;
    9.0) echo "hopper-$TEI_VERSION" ;;
    10.0|10.3) echo "100-$TEI_VERSION" ;;
    12.0) echo "120-$TEI_VERSION" ;;
    12.1) echo "121-$TEI_VERSION" ;;
    *) echo "cuda-$TEI_VERSION"; return 1 ;;
  esac
}

tei_cpu_tag() { # tei_cpu_tag [ARCH]
  [[ ${1:-x86_64} == aarch64 || ${1:-} == arm64 ]] && echo "cpu-arm64-$TEI_VERSION" || echo "cpu-$TEI_VERSION"
}

# nvidia-smi helpers (GPU index -> value)
gpu_compute_cap() { nvidia-smi -i "$1" --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d ' '; }
gpu_total_mib()   { nvidia-smi -i "$1" --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc 0-9; }
gpu_name()        { nvidia-smi -i "$1" --query-gpu=name --format=csv,noheader 2>/dev/null | head -1; }

# VRAM budget (GB) of the services that share a GPU with the language model when there is only one GPU:
# embeddings + reranking (two TEI processes), speech (Whisper large-v3-turbo + Kokoro, loaded at start),
# and the CUDA context and working memory ComfyUI needs to run models that it offloads to system RAM.
VRAM_SUPPORT_GB=3.5
VRAM_SPEECH_GB=3
VRAM_COMFY_MIN_GB=1.5
VRAM_LLM_MAX_FRACTION=0.90


# vram_plan TOTAL_MIB GPU_COUNT [LLM_NEED_GB] [CODER_GB]
# Prints "LLM_FRACTION COMFYUI_RESERVE_GB STATUS", where STATUS is:
#   ok       everything fits
#   tight    the language model fits only by squeezing ComfyUI/speech (media will be slow or fail)
#   too-small the language model will not fit next to the embedding models
# CODER_GB > 0: the autocomplete model runs on the media GPU (two or more GPUs only), so ComfyUI keeps that
# much more free there. On GPU 0 it did not fit: the chat model takes ~0.75 GiB more than its share (CUDA
# context, non-torch memory), which left the autocomplete model 2.6 of the 3.3 GiB it needs at start-up.
vram_plan() {
  awk -v total_mib="$1" -v gpus="$2" -v need="${3:-0}" -v coder="${4:-0}" -v sup="$VRAM_SUPPORT_GB" \
      -v sp="$VRAM_SPEECH_GB" -v cmin="$VRAM_COMFY_MIN_GB" -v cap="$VRAM_LLM_MAX_FRACTION" '
    function floor2(x) { return int(x * 100) / 100 }
    BEGIN {
      if (gpus + 0 > 1) {   # LLM alone on GPU 0; the autocomplete model, if any, beside the media services
        r = 8
        if (coder + 0 > 0) r += int(coder + 0.999)
        printf "%.2f %d ok\n", cap, r; exit
      }
      t = total_mib / 1024
      if (t <= 0) { printf "%.2f 1 ok\n", cap; exit }
      f = (t - sup - sp - cmin) / t
      if (f > cap) f = cap
      f = floor2(f)
      if (need <= 0 || f * t >= need) { printf "%.2f 1 ok\n", f; exit }
      # Give the language model what it needs if the embedding models still fit next to it.
      f2 = (need + 0.5) / t
      if (f2 > cap) f2 = cap
      f2 = int(f2 * 100 + 0.999) / 100
      if ((1 - f2) * t >= sup && f2 * t >= need) { printf "%.2f 1 tight\n", f2; exit }
      f3 = floor2((t - sup) / t); if (f3 > cap) f3 = cap
      printf "%.2f 1 too-small\n", f3
    }'
}

# llm_env_gpu_default GPU_COUNT TOTAL_MIB: the llm.env a new GPU-mode install starts with. On one GPU where the
# default (64k context, ~19.5 GB) does not fit next to embeddings, reranking, speech and ComfyUI (24 GB cards:
# L4, RTX 4090), a compact one: 16k context, no CUDA graphs, at most 16 requests at once. Measured on one L4:
# 16,384 tokens of context with 23.5k tokens of KV cache next to every other service, where the default left
# the embedding models unable to start (docs/GPU_SETUP.md#one-gpu).
llm_env_gpu_default() {
  local gpus=$1 total=$2 len=65536 vram=19.5 extra="" note="fits one 24 GB GPU with long context" status
  if (( gpus == 1 )); then
    read -r _ _ status <<<"$(vram_plan "$total" 1 19.5 0)"
    if [[ $status != ok ]]; then
      len=16384 vram=16 extra=" --max-num-seqs 16 --enforce-eager"
      note="compact settings for one GPU shared with the media services (docs/GPU_SETUP.md#one-gpu)"
    fi
  fi
  cat <<LLM
# GPU mode: vLLM. Default model: gpt-oss-20b (Apache-2.0), $note.
VIRELO_LLM_PATH=/models/openai/gpt-oss-20b
VIRELO_LLM_MAX_LEN=$len
# VRAM the model needs at this context length (GB): the installer sizes VIRELO_LLM_GPU_MEMORY from it.
VIRELO_LLM_VRAM_GB=$vram
VIRELO_LLM_GPU_MEMORY=0.90
VIRELO_LLM_ARGS="--tool-call-parser openai --enable-auto-tool-choice --reasoning-parser openai_gptoss$extra"
LLM
}

# The VRAM the configured language model needs (GB), from llm.env, or 0 when unknown.
llm_need_gb() { # llm_need_gb LLM_ENV
  local v; v=$(kv_get "$1" VIRELO_LLM_VRAM_GB)
  [[ -n $v ]] && { echo "$v"; return; }
  # Older llm.env files predate VIRELO_LLM_VRAM_GB; the default model's need is known.
  [[ $(kv_get "$1" VIRELO_LLM_PATH) == /models/openai/gpt-oss-20b ]] && echo 19.5 || echo 0
}

apply_cpu_settings() {
  auto_set "$VIRELO_ENV_FILE" TEI_CPU_VERSION "$(tei_cpu_tag "$(uname -m)")" "cpu-$TEI_VERSION"
}

# Recompute the GPU-derived settings on every install/update run (GPUs can be added or removed).
apply_gpu_settings() { # apply_gpu_settings LLM_ENV
  local llm_env=$1 n media cc tag total plan frac reserve status need arch
  arch=$(uname -m)
  n=$(gpu_count)
  # GPU 0 serves the language model; embeddings, reranking, speech and ComfyUI use GPU 1 when there is one.
  if (( n > 1 )); then media=1; else media=0; fi
  auto_set "$VIRELO_ENV_FILE" VIRELO_MEDIA_GPU "$media" 0 1
  media=$(env_get VIRELO_MEDIA_GPU)
  if [[ ! $media =~ ^[0-9]+$ ]] || (( media >= n )); then
    warn "VIRELO_MEDIA_GPU=$media, but this machine has $n GPU(s): using GPU 0"
    media=0; env_set VIRELO_MEDIA_GPU 0
  fi

  cc=$(gpu_compute_cap "$media")
  if tag=$(tei_gpu_tag "$cc" "$arch"); then
    ok "GPU $media: $(gpu_name "$media"), compute capability $cc: embeddings image $tag"
  else
    warn "GPU $media: compute capability '${cc:-unknown}' has no dedicated embeddings image; using the generic $tag"
  fi
  auto_set "$VIRELO_ENV_FILE" TEI_GPU_VERSION "$tag" "89-$TEI_VERSION"

  total=$(gpu_total_mib 0)
  need=$(llm_need_gb "$llm_env")
  local coder_gb=0
  if autocomplete_on; then coder_gb=$(kv_get "$(coder_env_file)" VIRELO_CODER_VRAM_GB); fi
  plan=$(vram_plan "${total:-0}" "$n" "$need" "${coder_gb:-0}")
  read -r frac reserve status <<<"$plan"
  auto_set "$llm_env" VIRELO_LLM_GPU_MEMORY "$frac" 0.90 0.78 0.85
  if [[ ${coder_gb:-0} != 0 ]]; then auto_set "$VIRELO_ENV_FILE" VIRELO_CODER_GPU "$media" 0; fi
  auto_set "$VIRELO_ENV_FILE" COMFYUI_RESERVE_VRAM "$reserve"
  local gb; gb=$(awk -v t="${total:-0}" 'BEGIN{printf "%.0f", t/1024}')
  case $status in
    ok)
      (( n > 1 )) || info "One GPU (${gb} GB) shared by the language model ($frac of it) and the media services"
      [[ ${coder_gb:-0} == 0 ]] || info "The autocomplete model (~${coder_gb} GB) runs on GPU $media with the media services" ;;
    tight)
      warn "One ${gb} GB GPU: the language model needs ~${need} GB, so it gets $frac of the GPU and image/video generation and speech share the rest. They will be slow or fail with out-of-memory errors. A second GPU (VIRELO_MEDIA_GPU) or a smaller model in llm.env avoids this." ;;
    too-small)
      warn "One ${gb} GB GPU is too small for the language model (~${need} GB) next to the embedding models. Use the one-GPU settings in docs/GPU_SETUP.md#one-gpu (16k context) in $llm_env, a smaller model, or add a GPU." ;;
  esac
}

# ------------------------------------------------------------------ autocomplete (optional, GPU mode)
# A small fill-in-the-middle code model on the second GPU, next to the media services, for inline completion in editors
# (docs/FIM_AUTOCOMPLETE.md). Turned on with install.sh --autocomplete (VIRELO_AUTOCOMPLETE=1 in virelo.env), which
# adds the compose profile `autocomplete`; it needs a second GPU for the media services, because GPU 0 then
# holds both language models.
AUTOCOMPLETE_REPO=Qwen/Qwen2.5-Coder-1.5B

write_coder_env() { # the default autocomplete model; an existing coder.env is kept
  local f; f=$(coder_env_file)
  [[ -f $f ]] && return 0
  cat >"$f" <<CODER
# Autocomplete model (fill-in-the-middle), served by vLLM on the second GPU. docs/FIM_AUTOCOMPLETE.md
# has the benchmark behind this choice and how to switch. After a change: sudo ./install.sh (re-plans GPU 0).
VIRELO_CODER_REPO=$AUTOCOMPLETE_REPO
VIRELO_CODER_PATH=/models/$AUTOCOMPLETE_REPO
VIRELO_CODER_MAX_LEN=8192
# KV cache in bytes: 512 MiB holds about 18,700 tokens of this model (16 requests at once, 8K each at most).
VIRELO_CODER_KV_BYTES=536870912
# What the whole server uses on the GPU (GiB; 2.7 measured with these settings): the chat model gets the rest.
VIRELO_CODER_VRAM_GB=3.0
# FP8 weights, quantised when loading: as accurate as BF16 in the benchmark, faster, half the memory.
VIRELO_CODER_ARGS="--quantization fp8"
CODER
  chmod 644 "$f"
}

# apply_autocomplete GPU_MODE(0/1): add or remove the profile from VIRELO_PROFILES per VIRELO_AUTOCOMPLETE.
apply_autocomplete() {
  local gpu_mode=$1 want profiles
  want=$(env_get VIRELO_AUTOCOMPLETE)
  profiles=$(env_get VIRELO_PROFILES); profiles=${profiles//,autocomplete/}
  if [[ $want == 1 ]]; then
    if (( ! gpu_mode )); then
      warn "Autocomplete needs GPU mode; not enabled (it stays configured for when the GPUs are used again)"
    elif (( $(gpu_count) < 2 )); then
      warn "Autocomplete needs two GPUs (GPU 0 holds the chat model, the second GPU the autocomplete model and the media services); not enabled"
    else
      write_coder_env
      profiles="$profiles,autocomplete"
    fi
  fi
  env_set VIRELO_PROFILES "$profiles"
}
