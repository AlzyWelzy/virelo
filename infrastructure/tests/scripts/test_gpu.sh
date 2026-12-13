#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# gpu.sh: embeddings image per GPU architecture, VRAM budget on one GPU, settings recomputed per run.
source "$(dirname "$0")/assert.sh"
t_sandbox
source "$(dirname "$0")/../../install/lib.sh"
source "$(dirname "$0")/../../install/gpu.sh"
set +e

for pair in 7.5:turing-1.10.0 8.0:1.10.0 8.6:86-1.10.0 8.7:86-1.10.0 8.9:89-1.10.0 9.0:hopper-1.10.0 \
            10.0:100-1.10.0 12.0:120-1.10.0 12.1:121-1.10.0; do
  t_eq "${pair#*:}" "$(tei_gpu_tag "${pair%%:*}")" "TEI tag for compute capability ${pair%%:*}"
done
t_eq cuda-1.10.0 "$(tei_gpu_tag 6.1)" "unknown architecture -> generic CUDA image"
t_not "unknown architecture is reported" eval 'tei_gpu_tag 6.1 >/dev/null'
t_eq cuda-1.10.0 "$(tei_gpu_tag 8.9 aarch64)" "arm64 + Ada -> generic image"
t_eq 121-1.10.0 "$(tei_gpu_tag 12.1 aarch64)" "arm64 GB10"
t_eq cpu-1.10.0 "$(tei_cpu_tag x86_64)" "CPU image"
t_eq cpu-arm64-1.10.0 "$(tei_cpu_tag aarch64)" "CPU image on arm64"
# Every tag the installer can choose exists for this TEI version (checked against the registry by hand,
# 2026-12): keep this list in sync when TEI_VERSION changes.
t_eq 1.10.0 "$TEI_VERSION" "TEI version matches compose.yaml"
grep -q "text-embeddings-inference:\${TEI_GPU_VERSION:-89-$TEI_VERSION}" "$VIRELO_ROOT/compose.yaml"; t_ok "compose default GPU tag" test $? -eq 0
grep -q "text-embeddings-inference:\${TEI_CPU_VERSION:-cpu-$TEI_VERSION}" "$VIRELO_ROOT/compose.yaml"; t_ok "compose default CPU tag" test $? -eq 0

# vram_plan TOTAL_MIB GPUS NEED_GB -> fraction comfy_reserve status
t_eq "0.90 8 ok" "$(vram_plan 23034 2 19.5)" "two GPUs: LLM alone on GPU 0"
t_eq "0.82 1 ok" "$(vram_plan 46068 1 19.5)" "one 48 GB GPU: room for everything"
t_eq "0.74 1 ok" "$(vram_plan 32607 1 19.5)" "one 32 GB GPU"
t_eq "0.84 1 too-small" "$(vram_plan 23034 1 19.5)" "one 24 GB GPU: gpt-oss-20b does not fit next to embeddings"
t_eq "0.89 1 ok" "$(vram_plan 81559 1 19.5)" "one 80 GB GPU: (80-8)/80"
t_eq "0.90 1 ok" "$(vram_plan 163840 1 19.5)" "one 160 GB GPU: capped at 0.90"
read -r f _ st <<<"$(vram_plan 26624 1 19.5)"
t_eq tight "$st" "one 26 GB GPU: fits by squeezing media"
awk -v f="$f" 'BEGIN{exit !(f*26 >= 19.5 && (1-f)*26 >= 3.5)}'; t_ok "26 GB: LLM and embeddings both fit ($f)" test $? -eq 0
t_eq "0.64 1 ok" "$(vram_plan 23034 1 0)" "unknown model need: plain budget"
# With the autocomplete model (two GPUs): it runs on the media GPU; the chat model keeps GPU 0.
t_eq "0.90 11 ok" "$(vram_plan 23034 2 19.5 3.0)" "two GPUs + autocomplete: on the media GPU, ComfyUI keeps 3 GB more free"

# llm_env_gpu_default GPUS TOTAL_MIB: the llm.env a new GPU install writes
d=$(llm_env_gpu_default 2 23034)
t_contains "VIRELO_LLM_MAX_LEN=65536" "$d" "two 24 GB GPUs: 64k context"
t_eq "" "$(grep -- --enforce-eager <<<"$d")" "two GPUs: CUDA graphs on"
d=$(llm_env_gpu_default 1 23034)
t_contains "VIRELO_LLM_MAX_LEN=16384" "$d" "one L4 (22.5 GiB): 16k context"
t_contains "VIRELO_LLM_VRAM_GB=16" "$d" "one L4: needs 16 GB"
t_contains "--max-num-seqs 16 --enforce-eager\"" "$d" "one L4: no CUDA graphs, 16 requests at once"
t_eq "0.74 1 tight" "$(vram_plan 23034 1 16)" "one L4 with the compact settings: 0.74 (measured to work)"
t_contains "VIRELO_LLM_MAX_LEN=16384" "$(llm_env_gpu_default 1 24564)" "one RTX 4090 (24 GiB): 16k context"
t_contains "VIRELO_LLM_MAX_LEN=65536" "$(llm_env_gpu_default 1 32607)" "one 32 GB GPU: 64k context"
t_contains "VIRELO_LLM_MAX_LEN=65536" "$(llm_env_gpu_default 1 46068)" "one 48 GB GPU: 64k context"
t_eq "0.90 12 ok" "$(vram_plan 81559 2 19.5 3.5)" "autocomplete needing 3.5 GB: 4 GB more"

# apply_gpu_settings with a fake nvidia-smi
fake_gpus() { # fake_gpus COUNT CC MIB
  t_stub nvidia-smi "
n=$1
if [[ \$* == *-L* ]]; then for ((i=0;i<n;i++)); do echo \"GPU \$i: NVIDIA L4 (UUID: GPU-\$i)\"; done; exit 0; fi
case \$* in
  *compute_cap*) echo $2 ;;
  *memory.total*) echo $3 ;;
  *name*) echo 'NVIDIA L4' ;;
esac"
}
t_stub uname 'if [[ $1 == -m ]]; then echo x86_64; else /bin/uname "$@"; fi'   # an x86_64 server
llm=$VIRELO_DATA_DIR/config/llm.env
printf 'VIRELO_LLM_PATH=/models/openai/gpt-oss-20b\nVIRELO_LLM_VRAM_GB=19.5\nVIRELO_LLM_GPU_MEMORY=0.90\n' >"$llm"
env_set VIRELO_MEDIA_GPU 1   # written by an older installer on a 2-GPU machine

fake_gpus 2 8.9 23034
apply_gpu_settings "$llm" >/dev/null 2>&1
t_eq 1 "$(env_get VIRELO_MEDIA_GPU)" "2 GPUs: media on GPU 1"
t_eq 89-1.10.0 "$(env_get TEI_GPU_VERSION)" "L4 -> 89 image"
t_eq 0.90 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "2 GPUs: 0.90"
t_eq 8 "$(env_get COMFYUI_RESERVE_VRAM)" "2 GPUs: ComfyUI reserve 8"

fake_gpus 1 8.6 46068   # one GPU removed, and a different card
out=$(apply_gpu_settings "$llm" 2>&1)
t_eq 0 "$(env_get VIRELO_MEDIA_GPU)" "1 GPU: media GPU recomputed to 0"
t_eq 86-1.10.0 "$(env_get TEI_GPU_VERSION)" "A40-class card -> 86 image"
t_eq 0.82 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "1 GPU: fraction recomputed"
t_eq 1 "$(env_get COMFYUI_RESERVE_VRAM)" "1 GPU: ComfyUI reserve 1"

fake_gpus 1 8.9 23034
out=$(apply_gpu_settings "$llm" 2>&1)
t_contains "too small" "$out" "24 GB single GPU warns"

kv_set "$llm" VIRELO_LLM_GPU_MEMORY 0.70   # operator's choice
env_set VIRELO_MEDIA_GPU 5                 # out of range
out=$(apply_gpu_settings "$llm" 2>&1)
t_eq 0.70 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "hand-set fraction kept"
t_eq 0 "$(env_get VIRELO_MEDIA_GPU)" "out-of-range media GPU corrected"
t_contains "has 1 GPU" "$out" "out-of-range media GPU explained"

# Autocomplete: needs two GPUs; adds the profile, writes coder.env and puts the model on the media GPU.
kv_set "$llm" VIRELO_LLM_GPU_MEMORY 0.90; env_set VIRELO_LLM_GPU_MEMORY_AUTO 0.90
env_set VIRELO_PROFILES gpu; env_set VIRELO_AUTOCOMPLETE 1
fake_gpus 1 8.9 23034
out=$(apply_autocomplete 1 2>&1)
t_eq gpu "$(env_get VIRELO_PROFILES)" "one GPU: autocomplete not enabled"
t_contains "two GPUs" "$out" "one GPU: explained"
fake_gpus 2 8.9 23034
apply_autocomplete 1 >/dev/null 2>&1
t_eq gpu,autocomplete "$(env_get VIRELO_PROFILES)" "two GPUs: profile added"
t_eq 3.0 "$(kv_get "$(coder_env_file)" VIRELO_CODER_VRAM_GB)" "coder.env written"
t_eq "--quantization fp8" "$(kv_get "$(coder_env_file)" VIRELO_CODER_ARGS)" "coder.env: FP8 weights"
apply_gpu_settings "$llm" >/dev/null 2>&1
t_eq 0.90 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "chat share kept: the autocomplete model is not on GPU 0"
t_eq 1 "$(env_get VIRELO_CODER_GPU)" "autocomplete model on the media GPU"
t_eq 11 "$(env_get COMFYUI_RESERVE_VRAM)" "ComfyUI keeps room for it"
kv_set "$llm" VIRELO_LLM_GPU_MEMORY 0.85; env_set VIRELO_LLM_GPU_MEMORY_AUTO ""
apply_gpu_settings "$llm" >/dev/null 2>&1
t_eq 0.90 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "the old 0.85 split is replaced"
apply_autocomplete 1 >/dev/null 2>&1
t_eq gpu,autocomplete "$(env_get VIRELO_PROFILES)" "re-run: profile not duplicated"
env_set VIRELO_AUTOCOMPLETE 0; apply_autocomplete 1 >/dev/null 2>&1
t_eq gpu "$(env_get VIRELO_PROFILES)" "turned off: profile removed"
apply_gpu_settings "$llm" >/dev/null 2>&1
t_eq 0.90 "$(kv_get "$llm" VIRELO_LLM_GPU_MEMORY)" "turned off: chat share back to 0.90"
env_set VIRELO_AUTOCOMPLETE 1
t_contains "GPU mode" "$(apply_autocomplete 0 2>&1)" "CPU mode: not enabled, explained"

apply_cpu_settings >/dev/null
t_eq yes "$([[ $(env_get TEI_CPU_VERSION) == cpu-*1.10.0 ]] && echo yes)" "CPU mode sets the CPU image"
t_done
