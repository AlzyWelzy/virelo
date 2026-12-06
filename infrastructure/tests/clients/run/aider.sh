#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Aider with an OpenAI-compatible endpoint, configured by `virelo setup aider`. Aider edits the files it is
# given, commits each change with a message it writes, and with --auto-test runs the tests and keeps fixing
# while they fail.
source /run-scripts/connect.sh
eval "$(virelo setup aider --env)"
aider --version
exec aider --model openai/virelo-coder --yes-always --no-check-update --no-show-model-warnings --no-analytics \
  --auto-test --test-cmd "python -m pytest -q" --read test_inventory.py --message "$TASK" inventory.py
