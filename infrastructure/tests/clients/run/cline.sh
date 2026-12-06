#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Cline's command line with its OpenAI-compatible provider, set up with the command `virelo setup cline` prints.
source /run-scripts/connect.sh
virelo setup cline
cline --version
cline auth -p openai -b "$VIRELO_BASE_URL/v1" -m virelo-coder -k "$(virelo connect --print-key)" >/dev/null
exec cline -y "$TASK"
