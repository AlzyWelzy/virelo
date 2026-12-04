# Governance

Virelo is a young project with a small team. This document says how it is run
today and how that will change as it grows.

## Principles

- Virelo stays free software under AGPL-3.0-or-later. There is no copyright
  assignment and no CLA, so no single party can relicense contributions or
  take the project closed. See [LICENSE_DECISION.md](LICENSE_DECISION.md).
- The [FOSS policy](FOSS_POLICY.md) is binding on every decision: no billing,
  no telemetry, no central account, no closed edition.
- Decisions are made in public: in issues, pull requests and discussions on
  https://github.com/AlzyWelzy/virelo. Only security reports and Code of
  Conduct reports are handled privately.

## Roles

**Users and contributors.** Anyone who uses Virelo, reports a bug, answers a
question, writes documentation or sends a pull request. Contributions are
accepted under the Developer Certificate of Origin (see
[CONTRIBUTING.md](CONTRIBUTING.md)).

**Maintainers.** Maintainers review and merge pull requests, triage issues,
cut releases, handle security reports and enforce the Code of Conduct. They
have write access to the repository.

Current maintainers:

| GitHub account | Area |
| --- | --- |
| AlzyWelzy | Project lead; all areas |

## How decisions are made

1. Most changes are decided in the pull request: a maintainer approves and
   merges once review comments are resolved.
2. Larger changes (new components, new milestones, changes to the security
   model, licence or FOSS policy) start as an issue that explains the problem
   and the proposal, and stay open for comment for at least a week.
3. Maintainers seek consensus. If they cannot reach it, the project lead
   decides and records the reasoning in the issue.
4. The licence and the FOSS policy can only be changed in a way that keeps
   Virelo free software; the "or later" clause of the licence is not a way to
   move to a non-free licence.

## Becoming a maintainer

A contributor who has made sustained, good-quality contributions and reviews
over several months can be nominated by any maintainer. Existing maintainers
decide by consensus. Maintainers who are inactive for six months may be moved
to an emeritus list, and can return by asking.

## Changing this document

Changes to this document follow the "larger changes" process above.
