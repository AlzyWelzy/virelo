#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Speech and search model comparison on a running GPU install (see README.md in this directory).
#
#   run.sh fetch    download the public test sets (FLEURS, MIRACL, SciFact; LibriSpeech comes in `asr`)
#   run.sh setup    start the evaluation container (on its own network, never Virelo's) and install qwen-asr
#   run.sh asr      Qwen3-ASR 1.7B and 0.6B in the evaluation container, Whisper through Virelo's speech service
#   run.sh search   each embedding and reranker model in a throwaway TEI container, one at a time
#   run.sh clean    remove the containers and the network (results stay in $EVAL_ROOT)
#
# Models must be in $VIRELO_MODELS_DIR first, e.g.
#   stack.sh run --rm --no-deps migrate virelo-cli models pull Qwen/Qwen3-ASR-1.7B
set -eu

EVAL_ROOT=${EVAL_ROOT:-$HOME/virelo-eval}
MODELS=${VIRELO_MODELS_DIR:-/srv/virelo/models}
GPU=${EVAL_GPU:-1}
NET=virelo-eval
PY=virelo-eval-py
PY_IMAGE=${EVAL_PY_IMAGE:-virelo/comfyui:0.47.2} # has CUDA PyTorch and soundfile
TEI_IMAGE=ghcr.io/huggingface/text-embeddings-inference:${TEI_GPU_VERSION:-89-1.10.0}
HERE=$(cd "$(dirname "$0")" && pwd)
HF=https://huggingface.co/api/datasets

fetch() { # url dest
  [ -s "$2" ] && return 0
  curl -fL --retry 5 -o "$2.part" "$1" && mv "$2.part" "$2"
}

py() { # eval-dir script args...
  d=$1 s=$2
  shift 2
  docker exec -e EVAL_DIR="$d" "$PY" python -I "/scripts/$s" "$@"
}

case "${1:-}" in
fetch)
  mkdir -p "$EVAL_ROOT/asr/data" "$EVAL_ROOT/search/data"
  for c in hi_in de_de cmn_hans_cn; do
    fetch "$HF/google/fleurs/parquet/$c/test/0.parquet" "$EVAL_ROOT/asr/data/fleurs-$c-test.parquet"
  done
  for c in en de hi zh; do
    for p in corpus queries qrels; do
      fetch "$HF/mteb/MIRACLRetrievalHardNegatives/parquet/$c-$p/dev/0.parquet" "$EVAL_ROOT/search/data/miracl-$c-$p.parquet"
    done
  done
  fetch "$HF/mteb/scifact/parquet/corpus/corpus/0.parquet" "$EVAL_ROOT/search/data/scifact-corpus.parquet"
  fetch "$HF/mteb/scifact/parquet/queries/queries/0.parquet" "$EVAL_ROOT/search/data/scifact-queries.parquet"
  fetch "$HF/mteb/scifact/parquet/default/test/0.parquet" "$EVAL_ROOT/search/data/scifact-qrels.parquet"
  ;;
setup)
  docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
  docker rm -f "$PY" >/dev/null 2>&1 || true
  docker run -d --name "$PY" --user 0 --entrypoint sleep --network "$NET" --device "nvidia.com/gpu=$GPU" \
    -v "$MODELS:/models:ro" -v "$HERE:/scripts:ro" -v "$EVAL_ROOT/asr:/asr" -v "$EVAL_ROOT/search:/search" \
    "$PY_IMAGE" infinity >/dev/null
  # A throwaway container: installing into its system Python is fine (PEP 668 would refuse otherwise).
  docker exec "$PY" pip install -q --break-system-packages "qwen-asr==0.0.6" pyarrow
  ;;
asr)
  py /asr asr_eval.py prep
  py /asr asr_eval.py qwen Qwen3-ASR-1.7B
  py /asr asr_eval.py qwen Qwen3-ASR-0.6B
  # Both engines through Virelo's own speech service, on the backend network (qwen3 needs Qwen3-ASR-1.7B
  # installed; a clip it could not take falls back to Whisper and is counted).
  for engine in whisper qwen3; do
    docker run --rm --user 0 --network virelo_backend -e EVAL_DIR=/asr -v "$HERE:/scripts:ro" -v "$EVAL_ROOT/asr:/asr" \
      python:3.12-slim python -I /scripts/asr_eval.py service "$engine"
  done
  py /asr asr_eval.py score whisper service-qwen3 Qwen3-ASR-1.7B Qwen3-ASR-0.6B
  ;;
search)
  serve() { # name model-dir stage [qwen]
    docker rm -f eval-tei >/dev/null 2>&1 || true
    docker run -d --name eval-tei --network "$NET" --user 10001:10001 --device "nvidia.com/gpu=$GPU" \
      -e HF_HUB_OFFLINE=1 -e HUGGINGFACE_HUB_CACHE=/tmp/hf -e DO_NOT_TRACK=1 -v "$MODELS:/models:ro" \
      "$TEI_IMAGE" --model-id "/models/$2" --port 80 --auto-truncate --max-client-batch-size 64 --dtype float16 >/dev/null
    i=0
    until docker exec "$PY" python -I -c "import urllib.request;urllib.request.urlopen('http://eval-tei/health',timeout=5)" 2>/dev/null; do
      i=$((i + 1))
      if [ "$i" -gt 120 ]; then
        docker logs --tail 20 eval-tei
        exit 1
      fi
      sleep 5
    done
    py /search search_eval.py "$3" "$1" http://eval-tei ${4:+"$4"}
    docker rm -f eval-tei >/dev/null
  }
  serve bge-m3 BAAI/bge-m3 embed
  serve qwen3-embedding-0.6b Qwen/Qwen3-Embedding-0.6B embed qwen
  serve bge BAAI/bge-reranker-v2-m3 rerank
  # TEI 1.10 cannot serve Qwen3 as a classifier: score it with transformers in the evaluation container.
  py /search search_eval.py rerank qwen3 /models/tomaarsen/Qwen3-Reranker-0.6B-seq-cls qwen
  py /search search_eval.py score
  ;;
clean)
  docker rm -f eval-tei "$PY" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  ;;
*)
  sed -n '3,12p' "$0"
  exit 2
  ;;
esac
