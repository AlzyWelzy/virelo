# Development

How to work on Virelo and run its tests. Contribution rules (DCO sign-off,
SPDX headers, FOSS policy) are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## A development stack

Virelo is developed against a real stack on a Linux machine or VM. A GPU is
not required: CPU mode works for most backend and front-end work.

```sh
git clone https://github.com/AlzyWelzy/virelo.git
cd virelo
sudo ./install.sh --cpu-only --admin-email you@example.com   # serves http://localhost:8080
```

For CPU mode you also need to download a small model once; see
[models.md](models.md#cpu-mode-llamacpp). Use a separate machine or VM for
development, not a production installation: the end-to-end tests below
reset rate-limit counters and create (then delete) test accounts.

After changing code, rebuild and restart the affected services:

```sh
./infrastructure/install/stack.sh up -d --build api worker   # backend (migrations run first)
./infrastructure/install/stack.sh up -d --build web          # web app
./infrastructure/install/stack.sh up -d --build admin        # admin console
```

The front-ends call the API on the same origin, so test them through
Traefik at `http://localhost:8080`, not with a bare `npm run dev`.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/src/virelo/api/` | FastAPI app, routers, auth dependencies |
| `backend/src/virelo/agents/` | Chat agent and its tools |
| `backend/src/virelo/workflows/` | Temporal workflows and activities |
| `backend/src/virelo/db/` | Models, RLS session helper, Alembic migrations |
| `backend/src/virelo/security/` | Passwords, TOTP, tokens, encryption |
| `backend/src/virelo/services/` | Email, settings store, audit log |
| `backend/src/virelo/cli.py` | `virelo-cli` |
| `backend/tests/unit/` | Unit tests (no services needed) |
| `backend/tests/e2e/` | End-to-end tests against a running stack |
| `apps/web/`, `apps/admin/` | Next.js front-ends |
| `infrastructure/` | Install helpers, service configuration, `tests/e2e.sh` and `tests/durability.sh` |
| `tests/sql/` | Database-level tests |

## Backend checks

Python 3.12 and [uv](https://docs.astral.sh/uv/) are needed. Dependencies
are pinned in `backend/uv.lock`.

```sh
cd backend
uv sync --locked --group dev
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -q tests/unit
```

## Front-end checks

Node.js 22:

```sh
cd apps/web        # and the same in apps/admin
npm ci
npm run typecheck
npm run build
```

## Tests inside the stack: e2e.sh

`infrastructure/tests/e2e.sh` runs the backend test suites in a one-off
`api` container on the stack's network, with `backend/tests` mounted. Run
it as a user in the `docker` group, with the stack running:

```sh
infrastructure/tests/e2e.sh                                # unit + end-to-end tests
infrastructure/tests/e2e.sh tests/unit                     # any pytest arguments
infrastructure/tests/e2e.sh -x tests/e2e/test_m1_flow.py
```

`backend/tests/e2e/test_m1_flow.py` drives the whole M1 flow through
Traefik: sign-up, email verification, approval, sign-in with MFA, chat with
streamed tool calls, isolation between users, and the `/admin` and `/ops`
gates.

The test accounts use `@example.com` addresses (mail to them is never
delivered) and are removed afterwards. Creating and removing them needs the
database owner connection, which normal app containers do not get, so
`e2e.sh` passes it to the test container through the environment (never on
the command line). The test also clears the rate-limit counters in Valkey
before it starts.

Running pytest by hand in a plain `stack.sh run ... api` container no
longer works for the end-to-end tests, because that container has no owner
credentials. Use `e2e.sh`.

## Durability test

Kills the worker in the middle of a chat run and checks that the run still
completes, with exactly one saved answer:

```sh
infrastructure/tests/durability.sh
```

It starts `tests/e2e/test_durability.py` through `e2e.sh`, waits for the
run to begin, runs `docker kill virelo-worker-1`, starts the worker again
with `stack.sh up -d worker`, and waits for the test to pass.

## Row-level security test

Checks at the database level that one user cannot see or change another
user's workspace, that a user with no context sees nothing, and that
viewers cannot write. It runs in a transaction that is rolled back, so it
leaves no data behind:

```sh
./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_isolation.sql
```

It prints `PASS: row-level security isolation`, or stops with an error
starting with `FAIL:`.

## Shell scripts and compose file

```sh
git ls-files -z '*.sh' | xargs -0 shellcheck -S warning -x   # every shell script, as CI does
infrastructure/tests/scripts/run.sh                          # installer helper tests (Linux, bash 4+)
VIRELO_TEST_NETWORK=1 infrastructure/tests/scripts/run.sh    # ... plus a real resumable image download
docker run --rm -v "$PWD:/src:ro" -w /src ubuntu:24.04 \
  bash -c 'apt-get update -qq && apt-get install -y -qq jq curl >/dev/null && infrastructure/tests/scripts/run.sh'
for p in gpu cpu; do docker compose --env-file /path/to/test.env -f compose.yaml --profile $p config -q; done
```

The last `docker run` runs the tests as root, which `test_admin_scripts.sh`
(restore and uninstall) needs; it uses a scratch directory and fake
`restic`/`docker`/`systemctl`, never `/srv/virelo`.

## Database migrations

Migrations live in `backend/src/virelo/db/migrations/versions/` and run
automatically (the `migrate` service runs `virelo-cli db upgrade` before
the API and worker start). Add a new file after the last one (for example
`0003_<description>.py` with `down_revision = "0002"`). New tables that hold
workspace data need row-level security policies in the migration, and a
case in `tests/sql/rls_isolation.sql`.

## Continuous integration

`.github/workflows/ci.yml` runs on pushes to `main` and on pull requests:
backend lint and unit tests; migrations on a fresh Postgres plus the RLS
test; type checks and builds of both front-ends; shellcheck and a
`docker compose config` check; a check that every source file has an SPDX
header and that no billing or telemetry code exists; and, on pushes, a
CycloneDX SBOM of the source tree ([SBOM.md](../SBOM.md)). The end-to-end
and durability tests need a running stack with a model, so they are run on
a real installation, not in CI.

## Useful commands

```sh
./infrastructure/install/stack.sh exec api virelo-cli --help
./infrastructure/install/stack.sh exec postgres psql -U virelo -d virelo   # database shell (owner role)
./infrastructure/install/stack.sh logs -f api worker
```

The OpenAPI reference of the running API is at `/docs/api`.
