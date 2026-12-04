#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# GIT_ASKPASS helper for sandboxd's clone/push containers. The token arrives in the environment of that one
# git process (never in a file, a URL or the repository configuration).
case "$1" in
  Username*) printf '%s\n' "${VIRELO_GIT_USERNAME:-x-access-token}" ;;
  *) printf '%s\n' "${VIRELO_GIT_TOKEN:-}" ;;
esac
