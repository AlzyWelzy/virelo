#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Claude Code through the Anthropic-compatible endpoint.
export ANTHROPIC_BASE_URL="$VIRELO_BASE_URL/anthropic" ANTHROPIC_API_KEY="$VIRELO_KEY"
export ANTHROPIC_MODEL=virelo-coder ANTHROPIC_DEFAULT_HAIKU_MODEL=virelo-coder-fast
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 IS_SANDBOX=1
claude --version
exec claude -p "$TASK" --dangerously-skip-permissions
