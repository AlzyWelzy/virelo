#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Download the ComfyUI model files Virelo's workflow templates use, then link them into the
# /models/comfyui/<category>/ layout that extra_model_paths.yaml expects.
#
# Runs the existing backend image as UID 10001 so files are owned by the service user. Every file here
# is Apache-2.0 or BSD-3-Clause (see services/comfyui/README.md). Re-running is safe: downloads resume.
# Each repository is pinned to the commit the templates were tested with.
#
#   services/comfyui/scripts/pull-models.sh [all|flux|qwen|klein|wan|upscale]...
set -euo pipefail

DATA_DIR="${VIRELO_DATA_DIR:-/srv/virelo}"
IMAGE="${VIRELO_BACKEND_IMAGE:-virelo/backend:local}"

PULL_PREFIX="${VIRELO_PULL_NAME_PREFIX:-virelo-model-pull}"
n=0
pull() {
  n=$((n + 1))
  docker run --rm --name "$PULL_PREFIX-$$-$n" --user 10001:10001 \
    -e HF_HUB_DISABLE_TELEMETRY=1 -e DO_NOT_TRACK=1 \
    -v "$DATA_DIR/models:/models" -v "$DATA_DIR/secrets:/run/virelo-secrets:ro" \
    "$IMAGE" virelo-cli models pull "$@"
}

# link <category> <path under /models>
LINKS=()
link() { LINKS+=("$1|$2"); }

want() { [[ " $TARGETS " == *" all "* || " $TARGETS " == *" $1 "* ]]; }
TARGETS="${*:-all}"

if want flux; then
  pull Comfy-Org/flux1-schnell --revision d31e04067066d92c55ece2b01748dcc337725d7a --include flux1-schnell-fp8.safetensors
  link checkpoints Comfy-Org/flux1-schnell/flux1-schnell-fp8.safetensors
fi
if want qwen; then
  pull Comfy-Org/Qwen-Image_ComfyUI --revision 1f12b17be14c89b026c51a91d67c32f84bb047bc \
    --include split_files/diffusion_models/qwen_image_2512_fp8_e4m3fn.safetensors \
    --include split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors \
    --include split_files/vae/qwen_image_vae.safetensors
  pull lightx2v/Qwen-Image-2512-Lightning --revision 4609161e308ce82018a42c2a0c9b107e865bb751 --include Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors
  link diffusion_models Comfy-Org/Qwen-Image_ComfyUI/split_files/diffusion_models/qwen_image_2512_fp8_e4m3fn.safetensors
  link text_encoders Comfy-Org/Qwen-Image_ComfyUI/split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors
  link vae Comfy-Org/Qwen-Image_ComfyUI/split_files/vae/qwen_image_vae.safetensors
  link loras lightx2v/Qwen-Image-2512-Lightning/Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors
fi
if want klein; then
  pull Comfy-Org/flux2-klein --revision 5b3abca5c0dc1ecd4eaf3340868d09063fc1c965 \
    --include split_files/diffusion_models/flux-2-klein-4b.safetensors \
    --include split_files/text_encoders/qwen_3_4b.safetensors \
    --include split_files/vae/flux2-vae.safetensors
  link diffusion_models Comfy-Org/flux2-klein/split_files/diffusion_models/flux-2-klein-4b.safetensors
  link text_encoders Comfy-Org/flux2-klein/split_files/text_encoders/qwen_3_4b.safetensors
  link vae Comfy-Org/flux2-klein/split_files/vae/flux2-vae.safetensors
fi
if want wan; then
  pull Comfy-Org/Wan_2.2_ComfyUI_Repackaged --revision 5df3a4a3ed0628002308022198249dbbbd045d09 \
    --include split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors \
    --include split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors \
    --include split_files/vae/wan2.2_vae.safetensors
  link diffusion_models Comfy-Org/Wan_2.2_ComfyUI_Repackaged/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors
  link text_encoders Comfy-Org/Wan_2.2_ComfyUI_Repackaged/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors
  link vae Comfy-Org/Wan_2.2_ComfyUI_Repackaged/split_files/vae/wan2.2_vae.safetensors
fi
if want upscale; then
  pull Comfy-Org/Real-ESRGAN_repackaged --revision 5fd49b7b278836f48af63ecd314d0f98ab336105 --include RealESRGAN_x4plus.safetensors
  link upscale_models Comfy-Org/Real-ESRGAN_repackaged/RealESRGAN_x4plus.safetensors
fi

# Relative symlinks, so they resolve both on the host and inside containers that mount models at /models.
script='set -eu
for d in checkpoints diffusion_models text_encoders vae clip_vision loras upscale_models; do mkdir -p /models/comfyui/$d; done
for pair in "$@"; do
  cat=${pair%%|*}; rel=${pair#*|}
  ln -sfn "../../$rel" "/models/comfyui/$cat/$(basename "$rel")"
  echo "linked comfyui/$cat/$(basename "$rel")"
done'
docker run --rm --name "$PULL_PREFIX-$$-link" --user 10001:10001 -v "$DATA_DIR/models:/models" --entrypoint /bin/sh "$IMAGE" -c "$script" sh "${LINKS[@]}"
