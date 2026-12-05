#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Start ComfyUI headless for Virelo: API only on the internal network, no auto-update, no outbound calls.
set -eu

DATA=/data
mkdir -p "$DATA/input" "$DATA/output" "$DATA/temp" "$DATA/user"

# Job files are scratch: the platform copies results to object storage. Remove leftovers after a while.
RETENTION_MIN="${COMFYUI_RETENTION_MINUTES:-120}"
(
  while sleep 600; do
    find "$DATA/input" "$DATA/output" "$DATA/temp" -type f -mmin +"$RETENTION_MIN" -delete 2>/dev/null || true
  done
) &

# Give cached models back to the system after COMFYUI_IDLE_FREE_MINUTES (default 15) without jobs; 0 = never.
python /opt/virelo/idle_free.py &

# --force-output-rerun: a repeated request is served from ComfyUI's cache but still writes its output file,
# which matters because job files are deleted after a while.
# VRAM: GPU 1 is shared with the speech service and small models (about 8 GB together). ComfyUI keeps
# COMFYUI_RESERVE_VRAM GB free and offloads the rest of a large model to system RAM.
exec python /opt/comfyui/main.py \
  --listen 0.0.0.0 --port 8188 \
  --extra-model-paths-config /opt/virelo/extra_model_paths.yaml \
  --input-directory "$DATA/input" --output-directory "$DATA/output" \
  --temp-directory "$DATA/temp" --user-directory "$DATA/user" \
  --reserve-vram "${COMFYUI_RESERVE_VRAM:-8}" \
  --max-upload-size "${COMFYUI_MAX_UPLOAD_MB:-50}" \
  --offline --disable-product-tips --disable-all-custom-nodes --disable-metadata \
  --preview-method none --force-output-rerun \
  ${COMFYUI_EXTRA_ARGS:-}
