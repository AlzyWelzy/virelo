#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Starts vLLM with the model chosen in /virelo/llm.env (written by install.sh / the admin console).
#   VIRELO_LLM_PATH   local model directory, e.g. /models/openai/gpt-oss-20b
#   VIRELO_LLM_ARGS   extra vLLM arguments tuned for that model
set -euo pipefail
set -a; source /virelo/llm.env; set +a
: "${VIRELO_LLM_PATH:?set VIRELO_LLM_PATH in llm.env}"
if [[ ! -f "$VIRELO_LLM_PATH/config.json" ]]; then
  echo "Model not found at $VIRELO_LLM_PATH. Download it: ./infrastructure/install/stack.sh run --rm --no-deps migrate virelo-cli models pull <org/repo>" >&2
  sleep 60; exit 1
fi
# shellcheck disable=SC2086
exec vllm serve "$VIRELO_LLM_PATH" --host 0.0.0.0 --port 8000 \
  --served-model-name "${VIRELO_LLM_NAME:-virelo-chat}" \
  --gpu-memory-utilization "${VIRELO_LLM_GPU_MEMORY:-0.90}" \
  --max-model-len "${VIRELO_LLM_MAX_LEN:-32768}" \
  --disable-log-requests \
  ${VIRELO_LLM_ARGS:-}
