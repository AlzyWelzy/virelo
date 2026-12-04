#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Wrapper around the official SearXNG entrypoint.
#
# SearXNG reads server.secret_key from SEARXNG_SECRET. Use the value from the environment when one is given
# (for example from Virelo's generated secrets), otherwise generate a fresh random key at every start. The key
# signs SearXNG's preference cookies and image-proxy URLs; Virelo uses neither, so a per-start key is safe.
set -eu

if [ -z "${SEARXNG_SECRET:-}" ]; then
    SEARXNG_SECRET="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48)"
fi
if [ "${#SEARXNG_SECRET}" -lt 32 ]; then
    echo "SEARXNG_SECRET must be at least 32 characters" >&2
    exit 1
fi
export SEARXNG_SECRET

exec /usr/local/searxng/entrypoint.sh "$@"
