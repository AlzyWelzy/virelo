#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Continue's command line (cn) with an OpenAI-compatible model.
mkdir -p "$HOME/.continue"
cat >"$HOME/.continue/config.yaml" <<YAML
name: Virelo
version: 1.0.0
schema: v1
models:
  - name: Virelo coder
    provider: openai
    model: virelo-coder
    apiBase: $VIRELO_BASE_URL/v1
    apiKey: $VIRELO_KEY
    roles: [chat, edit, apply]
    capabilities: [tool_use]
YAML
chmod 600 "$HOME/.continue/config.yaml"
cn --version
exec cn -p --auto --config "$HOME/.continue/config.yaml" "$TASK"
