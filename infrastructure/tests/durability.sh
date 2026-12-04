#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Kill the worker in the middle of a chat run and check the run still completes exactly once.
set -euo pipefail
cd "$(dirname "$0")/../.."
STACK=./infrastructure/install/stack.sh
SIG=backend/tests/.run-started
rm -f "$SIG"
VIRELO_DURABILITY_TEST=1 ./infrastructure/tests/e2e.sh -x tests/e2e/test_durability.py &
TEST=$!
for _ in $(seq 1 240); do [[ -f $SIG ]] && break; sleep 0.5; done
[[ -f $SIG ]] || { echo "run never started"; kill $TEST; exit 1; }
sleep 2
echo "killing worker during run $(cat "$SIG")"
docker kill virelo-worker-1 >/dev/null
sleep 5
$STACK up -d worker >/dev/null 2>&1
wait $TEST
rm -f "$SIG"
