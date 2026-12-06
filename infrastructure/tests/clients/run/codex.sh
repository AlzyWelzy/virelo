#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Codex CLI through the Responses endpoint, configured by `virelo setup codex` (a `virelo` profile).
source /run-scripts/connect.sh
virelo setup codex
codex --version
exec codex exec --profile virelo --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check "$TASK"
