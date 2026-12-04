#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# CPU-only mode: llama.cpp server with a GGUF model (VIRELO_LLM_GGUF in llm.env).
set -eu
set -a; . /virelo/llm.env; set +a
: "${VIRELO_LLM_GGUF:?set VIRELO_LLM_GGUF in llm.env}"
exec /app/llama-server -m "$VIRELO_LLM_GGUF" --host 0.0.0.0 --port 8000 --alias "${VIRELO_LLM_NAME:-virelo-chat}" \
  -c "${VIRELO_LLM_MAX_LEN:-8192}" --jinja -t "$(nproc)" ${VIRELO_LLM_ARGS:-}
