#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# OpenHands' command line, headless, with an OpenAI-compatible endpoint.
export LLM_MODEL=openai/virelo-coder LLM_BASE_URL="$VIRELO_BASE_URL/v1" LLM_API_KEY="$VIRELO_KEY"
openhands --version
exec openhands --headless --override-with-envs -t "$TASK"
