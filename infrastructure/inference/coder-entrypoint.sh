#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Starts vLLM with the inline-completion (fill-in-the-middle) model chosen in /virelo/coder.env, written by
# install.sh --autocomplete (docs/FIM_AUTOCOMPLETE.md). It shares a GPU with the chat model, so its memory is set
# in bytes rather than as a share of the GPU:
#   VIRELO_CODER_PATH        local model directory, e.g. /models/Qwen/Qwen2.5-Coder-1.5B
#   VIRELO_CODER_MAX_LEN     context length (tokens)
#   VIRELO_CODER_KV_BYTES    KV cache size in bytes
#   VIRELO_CODER_GPU_MEMORY  share of the GPU vLLM checks is free at start-up (not a limit: KV_BYTES is)
#   VIRELO_CODER_ARGS        extra vLLM arguments
set -euo pipefail
set -a; source /virelo/coder.env; set +a
: "${VIRELO_CODER_PATH:?set VIRELO_CODER_PATH in coder.env}"
if [[ ! -f "$VIRELO_CODER_PATH/config.json" ]]; then
  echo "Autocomplete model not found at $VIRELO_CODER_PATH. Download it: sudo ./install.sh --autocomplete" >&2
  sleep 60; exit 1
fi
# shellcheck disable=SC2086
exec vllm serve "$VIRELO_CODER_PATH" --host 0.0.0.0 --port 8000 \
  --served-model-name virelo-autocomplete \
  --max-model-len "${VIRELO_CODER_MAX_LEN:-8192}" \
  --kv-cache-memory "${VIRELO_CODER_KV_BYTES:-536870912}" \
  --gpu-memory-utilization "${VIRELO_CODER_GPU_MEMORY:-0.15}" \
  --max-num-seqs "${VIRELO_CODER_MAX_SEQS:-16}" \
  --disable-log-requests \
  ${VIRELO_CODER_ARGS:-}
