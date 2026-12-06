#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Cline's command line with its OpenAI-compatible provider.
cline --version
cline auth -p openai -k "$VIRELO_KEY" -m virelo-coder -b "$VIRELO_BASE_URL/v1" >/dev/null
exec cline -y "$TASK"
