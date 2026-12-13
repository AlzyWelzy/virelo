#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Browser checks of the coding IDE and the video editor against the running stack (run as a docker-group user):
# open, edit, save, run, commit and the terminal in the IDE; clips, trims, a crossfade, music, text, save, reload
# and a draft render in the video editor; 390 px; no console errors or failed API calls.
#
#   infrastructure/tests/browser/run.sh                 # all checks
#   infrastructure/tests/browser/run.sh pw_video        # one of them (pw_ide, pw_ide_save, pw_video)
#
# Each check gets a fresh account seeded through the e2e harness (a copy of backend/tests plus seed_test.py, so
# the checkout is not touched), then runs Playwright in Virelo's browser image on the edge network. Screenshots
# land in a temporary directory that is printed at the end. Accounts are removed by the e2e stale cleanup.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../../install/lib.sh"
set +e  # lib.sh turns on -e; a failed check is counted, not the end of the run
cd "$VIRELO_ROOT" || exit 1
checks=("$@"); (( ${#checks[@]} )) || checks=(pw_ide pw_ide_save pw_video)
work=$(mktemp -d); tests=$(mktemp -d)
cp -r backend/tests/. "$tests/" && cp "$here/seed_test.py" "$tests/e2e/test_browser_seed.py"
cp "$here"/common.py "$here"/pw_*.py "$work/" && chmod -R a+rwX "$work" "$tests"
image=$(docker inspect "$(compose ps -q browser)" -f '{{.Config.Image}}' 2>/dev/null) || { echo "the browser service is not running"; exit 1; }
public=$(env_get VIRELO_PUBLIC_URL); network=virelo_edge  # compose.yaml names it
fails=0
for c in "${checks[@]}"; do
  echo "##### $c"
  VIRELO_TESTS_DIR=$tests "$here/../e2e.sh" tests/e2e/test_browser_seed.py >/dev/null 2>&1 || { echo "seeding failed"; fails=$((fails + 1)); continue; }
  cp "$tests/.pwui/seed.json" "$work/"
  docker run --rm --network "$network" --shm-size 512m -e PUBLIC_URL="$public" -e PYTHONPATH=/pw -v "$work:/pw" \
    --entrypoint python3 "$image" "/pw/$c.py" | tee "$work/$c.log"
  grep -q "^FAIL" "$work/$c.log" && fails=$((fails + 1))
done
# The seed and Python caches in $tests were written by containers as root: remove them the same way.
docker run --rm --user 0 -v "$tests:/t" --entrypoint sh "$image" -c 'rm -rf /t/* /t/.[!.]*' >/dev/null 2>&1
rm -rf "$tests" "$work/seed.json"
echo "screenshots and logs: $work"
exit $(( fails > 0 ))
