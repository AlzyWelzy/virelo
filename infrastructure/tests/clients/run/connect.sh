#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Sourced by each tool's script: save the key the way a user would (`virelo connect`; a container has no
# keychain, so it goes to the CLI's config file) and stop on errors.
set -eo pipefail
virelo connect "$VIRELO_BASE_URL" --key "$VIRELO_KEY" >/dev/null
unset VIRELO_KEY
