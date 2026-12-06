#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Kilo Code's command line, configured by `virelo setup kilo` (same format as OpenCode).
source /run-scripts/connect.sh
virelo setup kilo
eval "$(virelo setup kilo --env)"
kilo --version
exec kilo run -m virelo/virelo-coder "$TASK"
