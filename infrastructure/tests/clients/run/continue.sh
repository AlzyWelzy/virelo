#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Continue's command line (cn), configured by `virelo setup continue`.
source /run-scripts/connect.sh
virelo setup continue
eval "$(virelo setup continue --env)"
cn --version
exec cn -p --auto "$TASK"
