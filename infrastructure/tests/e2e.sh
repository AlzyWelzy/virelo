#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run the backend test suites inside the stack (needs a running stack; run as a docker-group user).
#
#   infrastructure/tests/e2e.sh            # unit + end-to-end
#   infrastructure/tests/e2e.sh tests/unit # any pytest arguments
#   VIRELO_TESTS_DIR=/tmp/my-tests infrastructure/tests/e2e.sh tests/e2e/test_x.py
#                                          # run a copy of backend/tests (new tests) against the stack
#   VIRELO_E2E_EXTERNAL=1 infrastructure/tests/e2e.sh tests/e2e/test_webhook_external.py
#                                          # opt-in tests that talk to public third-party test sites
#   VIRELO_E2E_AUTOCOMPLETE=1 infrastructure/tests/e2e.sh tests/e2e/test_gateway.py
#                                          # fail (not skip) when the autocomplete model is not available
#   VIRELO_E2E_INDEX_REPO=https://github.com/... infrastructure/tests/e2e.sh tests/e2e/test_code_index.py
#                                          # also index and embed a whole real repository, timed
#   VIRELO_E2E_HANDOFF=/some/dir ...      # mount /some/dir at /handoff (used by tests/clients/clients.sh)
#   E2E_SKIP_LLM=1 infrastructure/tests/e2e.sh tests/e2e/test_coding.py
#                                          # skip the tests that need the language model
#
# The e2e tests create and clean up their own @example.com accounts, so they need the database owner
# connection that normal app containers do not get. It is passed through the environment, not argv.
source "$(dirname "$0")/../install/lib.sh"
cd "$VIRELO_ROOT" || exit 1
VIRELO_DATABASE_OWNER_URL="postgresql+psycopg://virelo:$(env_get POSTGRES_PASSWORD)@postgres:5432/virelo"
export VIRELO_DATABASE_OWNER_URL
args=("$@"); (( ${#args[@]} )) || args=(tests/unit tests/e2e)
if [[ -n ${VIRELO_TESTS_DIR:-} && ! -d $VIRELO_TESTS_DIR/e2e ]]; then
  echo "VIRELO_TESTS_DIR must be a copy of backend/tests (no e2e/ in $VIRELO_TESTS_DIR)" >&2; exit 2
fi
handoff=()
[[ -z ${VIRELO_E2E_HANDOFF:-} ]] || handoff=(-e VIRELO_E2E_HANDOFF=/handoff -e VIRELO_E2E_CLIENTS -e VIRELO_E2E_HANDOFF_TIMEOUT -e VIRELO_E2E_HANDOFF_USERS -v "$VIRELO_E2E_HANDOFF:/handoff")
compose run --rm --no-deps --user 0 -e VIRELO_DATABASE_OWNER_URL -e VIRELO_DURABILITY_TEST -e VIRELO_DURABILITY_SIGNAL -e VIRELO_E2E_EXTERNAL -e VIRELO_E2E_AUTOCOMPLETE -e VIRELO_E2E_INDEX_REPO -e E2E_SKIP_LLM \
  "${handoff[@]}" -v "${VIRELO_TESTS_DIR:-$VIRELO_ROOT/backend/tests}:/app/tests" api \
  sh -c 'uv pip install -q pytest pytest-asyncio >/dev/null 2>&1 && pytest -q -p no:cacheprovider -W ignore "$@"' _ "${args[@]}"
