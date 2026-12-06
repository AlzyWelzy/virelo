#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Qwen Code with an OpenAI-compatible endpoint.
export OPENAI_BASE_URL="$VIRELO_BASE_URL/v1" OPENAI_API_KEY="$VIRELO_KEY" OPENAI_MODEL=virelo-coder
mkdir -p "$HOME/.qwen"
echo '{"security":{"auth":{"selectedType":"openai"}},"privacy":{"usageStatisticsEnabled":false}}' >"$HOME/.qwen/settings.json"
qwen --version
exec qwen --yolo "$TASK"
