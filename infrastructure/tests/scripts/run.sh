#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run the install/update/restore script tests. Linux (GNU coreutils) and bash 4+ needed; no root, no
# running stack. Tests that need `docker compose` skip themselves without it.
#   infrastructure/tests/scripts/run.sh                         # all tests
#   VIRELO_TEST_NETWORK=1 infrastructure/tests/scripts/run.sh   # also download a small image for real
set -uo pipefail
cd "$(dirname "$0")" || exit 1
rc=0
for t in test_*.sh; do bash "$t" || rc=1; done
exit $rc
