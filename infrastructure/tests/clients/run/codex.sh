#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Codex CLI through the Responses endpoint, as a custom model provider.
mkdir -p "$HOME/.codex"
cat >"$HOME/.codex/config.toml" <<TOML
model = "virelo-coder"
model_provider = "virelo"

[model_providers.virelo]
name = "Virelo"
base_url = "$VIRELO_BASE_URL/v1"
env_key = "VIRELO_KEY"
wire_api = "responses"
TOML
codex --version
exec codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check "$TASK"
