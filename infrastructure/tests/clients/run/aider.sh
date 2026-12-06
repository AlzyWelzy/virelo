#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Aider with an OpenAI-compatible endpoint. Aider edits the files it is given; it runs the tests itself with
# --auto-test and keeps fixing while they fail.
export OPENAI_API_BASE="$VIRELO_BASE_URL/v1" OPENAI_API_KEY="$VIRELO_KEY"
aider --version
exec aider --model openai/virelo-coder --yes-always --no-check-update --no-show-model-warnings --no-analytics \
  --no-auto-commits --auto-test --test-cmd "python -m pytest -q" --read test_inventory.py \
  --message "$TASK" inventory.py
