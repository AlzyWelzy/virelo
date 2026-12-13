#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# CPU-only mode: llama.cpp server with a GGUF model (VIRELO_LLM_GGUF in llm.env).
set -eu
set -a; . /virelo/llm.env; set +a
: "${VIRELO_LLM_GGUF:?set VIRELO_LLM_GGUF in llm.env}"
# Threads: half the CPUs by default (VIRELO_LLM_THREADS to change it). llama.cpp's threads wait for each other
# at every step, so with one thread per CPU, any other busy process (embeddings, the database, the API during
# an agent run) stalls them all: on the reference server's 16 CPUs, 16 threads fell to 0.2 tokens/s next to a
# 4-CPU load where 8 threads gave 28 tokens/s, as fast as 16 on an idle machine.
n=$(nproc); threads=${VIRELO_LLM_THREADS:-$(( n / 2 ))}; [ "$threads" -ge 1 ] || threads=1
exec /app/llama-server -m "$VIRELO_LLM_GGUF" --host 0.0.0.0 --port 8000 --alias "${VIRELO_LLM_NAME:-virelo-chat}" \
  -c "${VIRELO_LLM_MAX_LEN:-8192}" --jinja -t "$threads" ${VIRELO_LLM_ARGS:-}
