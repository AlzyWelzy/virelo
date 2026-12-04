# FOSS policy

Virelo is free and open-source software, and stays that way. This policy is
binding on the project: pull requests that break it are not merged (see
[CONTRIBUTING.md](CONTRIBUTING.md) and [GOVERNANCE.md](GOVERNANCE.md)).

## 1. Licence

All Virelo code is AGPL-3.0-or-later, and every source file carries
`SPDX-License-Identifier: AGPL-3.0-or-later`. Copyright belongs to "The
Virelo contributors". No CLA, no copyright assignment. See
[LICENSE_DECISION.md](LICENSE_DECISION.md).

## 2. No commerce in the code

Virelo contains no billing, payments, subscriptions, credits, plans, tiers,
licence keys, feature gates for paying customers, or trial periods.

Resource limits exist only to keep a shared server fair, and they are set by
the installation's own administrators: concurrent runs, daily tokens and
number of workspaces per user (see
[docs/administration.md](docs/administration.md)). They have no price.

## 3. No telemetry

Virelo never sends usage data, crash reports, analytics or "phone home"
pings anywhere. Bundled components are configured the same way:

| Component | Setting in compose.yaml or Dockerfiles |
| --- | --- |
| Traefik | `--global.checkNewVersion=false`, `--global.sendAnonymousUsage=false` |
| Grafana | `GF_ANALYTICS_REPORTING_ENABLED`, `GF_ANALYTICS_CHECK_FOR_UPDATES`, `GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES`, `GF_SNAPSHOTS_EXTERNAL_ENABLED` and `GF_NEWS_NEWS_FEED_ENABLED` all `false`; `GF_SECURITY_DISABLE_GRAVATAR=true` (no avatar requests to Gravatar) |
| Grafana Alloy | started with `--disable-reporting` |
| vLLM | `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`, and `HF_HUB_OFFLINE=1` by default |
| Loki | `analytics.reporting_enabled: false` in `infrastructure/monitoring/loki.yaml` |
| Next.js (web, admin) | `NEXT_TELEMETRY_DISABLED=1` at build and run time |

Virelo makes outbound connections only when you ask it to: installing
packages and images, downloading models from Hugging Face, sending email
through the provider you configured, `fetch_url` calls made by the chat
agent, and `update.sh` pulling from git. If you find any other outbound
connection, report it as a bug.

## 4. No central account

There is no Virelo cloud, account server or licence server. Each
installation is fully self-hosted and has its own users, stored in its own
database. Planned features keep this rule: the Community Hub (M7) will be
backed by a git index, and OIDC single sign-on (M7) will connect to an
identity provider *you* choose.

## 5. No enterprise edition

There is no paid, closed or "open core" edition, and features are not held
back for one. Everything is in this repository.

## 6. Local AI first

Models run on your own hardware (vLLM on GPU, llama.cpp on CPU). Paid
external AI APIs are never used by default. Bringing your own API keys for
external providers is planned for M7; it will be off by default, opt-in per
installation, and the keys will be stored encrypted.

## 7. Open models

Default and planned models use licences that allow commercial and
non-commercial use. Models with non-commercial licences (such as
FLUX.1-dev) are not used as defaults. See
[MODEL_LICENSES.md](MODEL_LICENSES.md).

## 8. Your data stays yours

All data stays on your server under `/srv/virelo`. Backups are local and
encrypted (`backup.sh`), `uninstall.sh` can delete everything, and the
database schema is documented in the code so you can always get your data
out.
