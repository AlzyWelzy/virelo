#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Kill the worker in the middle of a run and check the run still completes exactly once.
#
#   infrastructure/tests/durability.sh                                # a chat run (test_durability.py)
#   infrastructure/tests/durability.sh tests/e2e/test_media_retry.py  # a 4-image job, killed after its first image
set -euo pipefail
TEST=${1:-tests/e2e/test_durability.py}
cd "$(dirname "$0")/../.."
SIG=backend/tests/.run-started
rm -f "$SIG"
VIRELO_DURABILITY_TEST=1 ./infrastructure/tests/e2e.sh -x "$TEST" &
PID=$!
for _ in $(seq 1 240); do [[ -f $SIG ]] && break; sleep 0.5; done
[[ -f $SIG ]] || { echo "run never started"; kill $PID; exit 1; }
sleep 2
echo "killing worker during run $(cat "$SIG")"
docker kill virelo-worker-1 >/dev/null
sleep 5
# The same container again: `compose up` could recreate its dependencies (postgres, temporal) as well.
docker start virelo-worker-1 >/dev/null
wait $PID
rm -f "$SIG"
