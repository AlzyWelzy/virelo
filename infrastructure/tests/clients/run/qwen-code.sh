#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Qwen Code with an OpenAI-compatible endpoint, configured by `virelo setup qwen-code`.
source /run-scripts/connect.sh
virelo setup qwen-code
eval "$(virelo setup qwen-code --env)"
qwen --version
exec qwen --yolo "$TASK"
