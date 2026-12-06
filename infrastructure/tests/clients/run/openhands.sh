#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# OpenHands' command line, headless, with an OpenAI-compatible endpoint, configured by `virelo setup openhands`.
source /run-scripts/connect.sh
eval "$(virelo setup openhands --env)"
export OPENHANDS_SUPPRESS_BANNER=1
openhands --version
exec openhands --headless --override-with-envs -t "$TASK"
