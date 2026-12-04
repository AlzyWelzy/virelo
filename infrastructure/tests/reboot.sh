#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Reboot survival: start a chat run, reboot the host mid-run, and (after boot) check it completed once.
#
#   sudo infrastructure/tests/reboot.sh start   # starts a run, records it, reboots in 5 s
#   infrastructure/tests/reboot.sh check        # after the host is back
source "$(dirname "$0")/../install/lib.sh"
cd "$VIRELO_ROOT" || exit 1
STATE=$VIRELO_ROOT/backend/tests/.reboot-run
VIRELO_DATABASE_OWNER_URL="postgresql+psycopg://virelo:$(env_get POSTGRES_PASSWORD)@postgres:5432/virelo"
export VIRELO_DATABASE_OWNER_URL
run() {
  compose run --rm --no-deps --user 0 -e VIRELO_DATABASE_OWNER_URL -v "$VIRELO_ROOT/backend/tests:/app/tests" api \
    sh -c 'uv pip install -q pytest >/dev/null 2>&1 && python -m tests.e2e.reboot_run "$@"' _ "$@"
}
case ${1:-} in
  start)
    require_root start
    run start | tee /dev/stderr | sed -n 's/^RUN=//p' >"$STATE"
    [[ -s $STATE ]] || fail "run did not start"
    info "Run $(cat "$STATE") is in flight; rebooting in 5 s"
    systemd-run --on-active=5 --unit virelo-reboot-test /bin/systemctl reboot >/dev/null ;;
  check)
    [[ -s $STATE ]] || fail "no recorded run; use: sudo $0 start"
    systemctl is-active -q virelo || fail "virelo.service is not active yet"
    run check "$(cat "$STATE")" && rm -f "$STATE" ;;
  *) fail "usage: $0 start|check" ;;
esac
