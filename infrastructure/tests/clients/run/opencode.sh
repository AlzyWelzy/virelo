#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# OpenCode with an OpenAI-compatible provider, configured by `virelo setup opencode`.
source /run-scripts/connect.sh
virelo setup opencode
eval "$(virelo setup opencode --env)"
opencode --version
exec opencode run -m virelo/virelo-coder "$TASK"
