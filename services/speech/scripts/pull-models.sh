#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Download the speech service's models into /srv/virelo/models (as UID 10001, resumable).
#   Kokoro-82M (Apache-2.0): weights, config and voice packs; no samples or eval images.
#   faster-whisper large-v3-turbo (MIT): CTranslate2 conversion of openai/whisper-large-v3-turbo.
#   Qwen3-TTS (Apache-2.0): the 1.7B VoiceDesign model, plus the CustomVoice (preset speakers) and Base (voice
#   cloning) models of the size the speech service uses (SPEECH_QWEN_SIZE). VIRELO_QWEN_TTS=0 skips them;
#   VIRELO_QWEN_TTS_SIZE=0.6b|1.7b picks the size (default 1.7b; about 13.5 GB with 1.7b, 9.5 GB with 0.6b).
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

if [[ ${VIRELO_QWEN_TTS:-1} != 0 ]]; then
  QX=(--exclude .gitattributes --exclude README.md)
  pull Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign --revision 5ecdb67327fd37bb2e042aab12ff7391903235d3 "${QX[@]}"
  case ${VIRELO_QWEN_TTS_SIZE:-1.7b} in
    0.6b)
      pull Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice --revision 85e237c12c027371202489a0ec509ded67b5e4b5 "${QX[@]}"
      pull Qwen/Qwen3-TTS-12Hz-0.6B-Base --revision 5d83992436eae1d760afd27aff78a71d676296fc "${QX[@]}" ;;
    *)
      pull Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice --revision 0c0e3051f131929182e2c023b9537f8b1c68adfe "${QX[@]}"
      pull Qwen/Qwen3-TTS-12Hz-1.7B-Base --revision fd4b254389122332181a7c3db7f27e918eec64e3 "${QX[@]}" ;;
  esac
fi
