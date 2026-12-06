#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Roo Code (the VS Code extension; it has no command line) with its OpenAI-compatible provider, in a pinned
# VS Code under a virtual display. The provider settings are the ones docs/CODING_TOOLS.md gives for its UI.
source /run-scripts/connect.sh
VIRELO_API_KEY=$(virelo connect --print-key)
export VIRELO_API_KEY
exec xvfb-run -a node /run-scripts/roo-code/run.js
