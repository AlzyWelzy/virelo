#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Claude Code through the Anthropic-compatible endpoint, configured by `virelo setup claude-code`.
source /run-scripts/connect.sh
virelo setup claude-code
export IS_SANDBOX=1  # lets --dangerously-skip-permissions run in this throwaway container
claude --version
exec claude --settings "$HOME/.claude/virelo-settings.json" -p "$TASK" --dangerously-skip-permissions
