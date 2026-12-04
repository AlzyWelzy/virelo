# Contributing to Virelo

Thank you for helping. Virelo is free software under AGPL-3.0-or-later and
is built in the open at https://github.com/AlzyWelzy/virelo.

## Ground rules

- Be kind and constructive. The [Code of Conduct](CODE_OF_CONDUCT.md) applies
  everywhere the project lives.
- **Security problems are not public issues.** Report them privately; see
  [SECURITY.md](SECURITY.md).
- Contributions must fit the [FOSS policy](FOSS_POLICY.md). Pull requests that
  add billing, payments, plans, licence keys, telemetry or phone-home code,
  a required central account, or paid external AI APIs enabled by default
  will not be merged.
- New models must have licences that allow commercial and non-commercial use
  (see [MODEL_LICENSES.md](MODEL_LICENSES.md)).
- New dependencies must have licences compatible with AGPL-3.0-or-later.
  Add direct dependencies to [DEPENDENCY_LICENSES.md](DEPENDENCY_LICENSES.md)
  and new container images to
  [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) in the same pull request.

## Developer Certificate of Origin (no CLA)

Virelo does not use a contributor licence agreement and does not ask you to
assign copyright. You keep the copyright in your work and license it to
everyone under AGPL-3.0-or-later.

Instead, every commit must be signed off under the
[Developer Certificate of Origin 1.1](https://developercertificate.org/). By
adding a `Signed-off-by` line you certify that you wrote the change, or
otherwise have the right to submit it under the project's licence.

Sign off with `-s`:

```sh
git commit -s -m "Fix the session expiry check"
```

This adds a line with the name and email from your git configuration:

```text
Signed-off-by: Your Name <you@example.com>
```

Use your real name (or the name you are publicly known by). To fix a commit
you forgot to sign off, run `git commit --amend -s` (or
`git rebase --signoff main` for several commits) and force-push your branch.
Pull requests with commits that are not signed off will not be merged.

## Licence headers

Every source file starts with an SPDX identifier in the file's comment style
(CI checks `.py`, `.ts`, `.tsx`, `.sh`, `.sql`, `.yml`, `.yaml` and `.css`
files):

```python
# SPDX-License-Identifier: AGPL-3.0-or-later
```

```ts
// SPDX-License-Identifier: AGPL-3.0-or-later
```

```sql
-- SPDX-License-Identifier: AGPL-3.0-or-later
```

Do not add per-file copyright lines; the copyright holder is "The Virelo
contributors" (see [COPYRIGHT](COPYRIGHT)). Code copied from another project
keeps its original notice and licence, which must be AGPL-compatible; say so
in the pull request.

## Making a change

1. For anything larger than a small fix, open an issue first so we can agree
   on the approach.
2. Fork, create a branch, make the change.
3. Set up a development stack and run the tests: see
   [docs/development.md](docs/development.md).
4. Keep the style of the surrounding code:
   - Python: `uv run ruff check src tests` and
     `uv run ruff format --check src tests` in `backend/` (line length 110,
     Python 3.12). CI runs both.
   - TypeScript: `npm run typecheck` in `apps/web` and `apps/admin`.
   - Shell: `bash` with `set -Eeuo pipefail`; CI runs
     `shellcheck -S warning -x` on every script.
5. Database changes need an Alembic migration under
   `backend/src/virelo/db/migrations/versions/`. Any new table that holds
   workspace data needs row-level security policies, and
   `tests/sql/rls_isolation.sql` should cover it.
6. Permissions and limits belong in code, not in model prompts.
7. Update the documentation and add a line to the `Unreleased` section of
   [CHANGELOG.md](CHANGELOG.md).
8. Open a pull request. Describe what changed, why, and how you tested it.

## Commit messages

Write a short summary line in the imperative ("Add", "Fix", "Remove"), then a
blank line and an explanation if needed. One logical change per commit.

## Reviews

A maintainer reviews every pull request. Reviews look at correctness,
security, tests, documentation and fit with the roadmap. How decisions are
made is described in [GOVERNANCE.md](GOVERNANCE.md).
