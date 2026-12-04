#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Download the speech service's models into /srv/virelo/models (as UID 10001, resumable).
#   Kokoro-82M (Apache-2.0): weights, config and voice packs; no samples or eval images.
#   faster-whisper large-v3-turbo (MIT): CTranslate2 conversion of openai/whisper-large-v3-turbo.
# Each repository is pinned to the commit the service was tested with.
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
pull hexgrad/Kokoro-82M --revision f3ff3571791e39611d31c381e3a41a3af07b4987 --include kokoro-v1_0.pth --include config.json --include 'voices/*.pt'
pull mobiuslabsgmbh/faster-whisper-large-v3-turbo --revision 0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf --exclude '.gitattributes' --exclude 'README.md'
