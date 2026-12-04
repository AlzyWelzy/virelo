## What and why

<!-- What does this change, and why? Link the issue it addresses: "Fixes #123". -->

## How it was tested

<!-- Commands you ran and what you saw. Say plainly what you could not test. -->

- [ ] Backend: `uv run ruff check src tests`, `uv run ruff format --check src tests`, `uv run pytest -q tests/unit` (in `backend/`)
- [ ] Front-end: `npm run typecheck` and `npm run build` (in `apps/web` and/or `apps/admin`)
- [ ] Shell: `shellcheck -S warning -x` on changed scripts
- [ ] On a running stack: `infrastructure/tests/e2e.sh` (and `infrastructure/tests/durability.sh` for workflow changes)
- [ ] Database: new migration under `backend/src/virelo/db/migrations/versions/`; new workspace tables have row-level security and a case in `tests/sql/rls_isolation.sql`
- [ ] Not applicable / docs only

## Checklist

- [ ] Every commit is signed off under the DCO (`git commit -s`). See CONTRIBUTING.md.
- [ ] New source files start with `SPDX-License-Identifier: AGPL-3.0-or-later`.
- [ ] No billing, payments, plans, licence keys, telemetry or phone-home code, no required central account, and no dependency on a paid external service enabled by default (FOSS_POLICY.md).
- [ ] New dependencies, container images or models are AGPL-compatible / openly licensed and added to DEPENDENCY_LICENSES.md, THIRD_PARTY_LICENSES.md or MODEL_LICENSES.md.
- [ ] Permissions and limits are enforced in code, not in prompts.
- [ ] Documentation is updated (README.md, docs/, IMPLEMENTATION_STATUS.md marks only tested things as VERIFIED), and CHANGELOG.md has a line under `Unreleased`.
- [ ] This is not a fix for an undisclosed security vulnerability (those go through SECURITY.md first).
