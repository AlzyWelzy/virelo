#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# OpenCode with an OpenAI-compatible provider.
mkdir -p "$HOME/.config/opencode"
cat >"$HOME/.config/opencode/opencode.json" <<JSON
{
  "\$schema": "https://opencode.ai/config.json",
  "provider": {
    "virelo": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Virelo",
      "options": { "baseURL": "$VIRELO_BASE_URL/v1", "apiKey": "{env:VIRELO_KEY}" },
      "models": { "virelo-coder": { "name": "Virelo coder", "tool_call": true } }
    }
  },
  "model": "virelo/virelo-coder",
  "permission": { "edit": "allow", "bash": "allow" }
}
JSON
opencode --version
exec opencode run "$TASK"
