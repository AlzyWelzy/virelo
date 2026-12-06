#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Kilo Code's command line with an OpenAI-compatible provider (same configuration format as OpenCode).
mkdir -p "$HOME/.config/kilo"
cat >"$HOME/.config/kilo/kilo.json" <<JSON
{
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
kilo --version
exec kilo run "$TASK"
