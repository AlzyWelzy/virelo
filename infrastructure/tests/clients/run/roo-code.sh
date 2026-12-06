#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Roo Code (the VS Code extension; it has no command line) with its OpenAI-compatible provider, in a pinned
# VS Code under a virtual display. The provider settings are the ones docs/CODING_TOOLS.md gives for its UI.
source /run-scripts/connect.sh
VIRELO_API_KEY=$(virelo connect --print-key)
export VIRELO_API_KEY
# A virtual display. (xvfb-run waits for a signal that does not arrive when the container runs as a non-root
# user, so start Xvfb directly.)
Xvfb :99 -screen 0 1280x1024x24 -nolisten tcp &
export DISPLAY=:99
for _ in $(seq 50); do [[ -e /tmp/.X11-unix/X99 ]] && break; sleep 0.1; done
exec node /run-scripts/roo-code/run.js
