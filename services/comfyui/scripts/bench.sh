#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Benchmark a workflow on a running ComfyUI container: wall time per run (from bench.py) and the peak GPU
# memory of the ComfyUI process, sampled every 200 ms with nvidia-smi.
#
#   bench.sh <comfyui-container> <docker-network> <workflow> [bench.py args...]
set -euo pipefail
CONTAINER=$1 NETWORK=$2 WORKFLOW=$3; shift 3
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="${BENCH_OUT:-$HERE/../bench/out}"
BACKEND_SRC="${BACKEND_SRC:-$HERE/../../../backend/src/virelo/media}"
mkdir -p "$OUT"

pids() { docker top "$CONTAINER" -eo pid | tail -n +2 | tr -s ' \n' ' '; }
PIDS=" $(pids) "
peak_file=$(mktemp)
echo 0 > "$peak_file"
(
  peak=0
  while :; do
    used=0
    while IFS=', ' read -r pid mem; do
      [[ " $PIDS " == *" $pid "* ]] && used=$((used + mem))
    done < <(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits 2>/dev/null)
    if (( used > peak )); then peak=$used; echo "$peak" > "$peak_file"; fi
    sleep 0.2
  done
) &
SAMPLER=$!
trap 'kill $SAMPLER 2>/dev/null || true; rm -f "$peak_file"' EXIT

docker run --rm --name "vdev-media-bench-$$" --network "$NETWORK" --user "$(id -u):$(id -g)" \
  -v "$BACKEND_SRC:/app/src/virelo/media:ro" \
  -v "$HERE/../workflows:/workflows:ro" -v "$HERE/bench.py:/bench.py:ro" -v "$OUT:/out" \
  ${BENCH_MOUNTS:-} \
  virelo/backend:local python /bench.py --url "http://$CONTAINER:8188" --workflows-dir /workflows \
  --workflow "$WORKFLOW" --out /out "$@"
sleep 0.5
echo "{\"workflow\": \"$WORKFLOW\", \"peak_process_vram_mib\": $(cat "$peak_file")}"
