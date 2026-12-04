# FOSS conversion gap report

Virelo was first specified as a commercial SaaS. Before any public release it
was converted into a free, self-hosted project under AGPL-3.0-or-later. This
report lists each SaaS element, what replaced it, and what is still missing.

Status as of milestone 1 (M1).

## Removed or changed

| SaaS element (original spec) | Change | Replacement in Virelo | Status |
| --- | --- | --- | --- |
| Razorpay, Stripe and Paddle payment integrations | Removed | None. There is no payment code. | Done |
| Subscription plans and tiers | Removed | One feature set for everyone. | Done |
| Subscription credits / usage metering for billing | Removed | Admin-set local quotas per user: concurrent runs (default 3), daily tokens (default unlimited), owned workspaces (default 20). Enforced in the API before a run starts. Usage is recorded per run for administrators, not for billing. | Done |
| Keycloak as identity provider | Removed | Built-in authentication: email + password (argon2id), email verification, password reset, TOTP MFA (mandatory for admins), sessions, API key authentication. | Done |
| Optional external identity provider | Changed | Optional OIDC single sign-on, pointing at a provider the administrator chooses. | **Not built** (M7) |
| Central account system across customers | Removed | Each installation has its own users and database. No account server. | Done |
| Self-service SaaS sign-up | Changed | Sign-up modes chosen by the local administrator: `approval` (default; verified users wait for an admin), `open`, or `invite` (admins invite people). | Done |
| Multi-tenant hosted platform | Changed | Self-hosted installation via `install.sh`; workspaces inside one installation are isolated with Postgres row-level security. | Done |
| Vendor-operated email | Changed | The administrator configures their own provider: SMTP, Amazon SES SMTP, Resend or Brevo. With none configured, messages wait in an outbox visible to admins. | Done |
| Vendor operations and monitoring | Changed | Monitoring stack shipped with every install (Prometheus, Loki, Alloy, Grafana, DCGM exporter) behind the admin MFA gate. | Done |
| Hosted backups | Changed | Local, encrypted restic backups with `backup.sh` and an optional daily timer. | Done (local only) |
| Paid external AI APIs | Changed | Local models only by default. Bring-your-own API keys, off by default. | Local: done. BYO keys: **not built** (M7) |
| Marketplace for agents/tools | Changed | Community Hub built into Virelo, backed by a git index of community agents, tools and workflows. No payments. | **Not built** (M7) |
| Product analytics / telemetry | Removed | None in Virelo's code. Usage reporting and other phone-home defaults of bundled components (Traefik, Grafana, Grafana Alloy, Loki, vLLM, Next.js) are switched off. See [FOSS_POLICY.md](FOSS_POLICY.md). | Done |
| Proprietary licence | Changed | AGPL-3.0-or-later, DCO, no CLA. | Done |

## Remaining gaps

| Gap | Impact | Plan |
| --- | --- | --- |
| OIDC single sign-on not built | Organisations with an existing identity provider must create local accounts. | M7 |
| Community Hub not built | No shared catalogue of agents, tools or workflows yet. | M7 |
| Bring-your-own external API keys not built | Only local models can be used. | M7, off by default |
| SBOMs only partly in CI | A CI job that builds a CycloneDX SBOM of the source tree on pushes to `main` is written but has not run yet. Image SBOMs and SBOMs attached to releases do not exist; users generate them (see [SBOM.md](SBOM.md)). | Add image SBOMs and attach them to releases |
| Off-site backups not built | `backup.sh` protects against mistakes and bad updates, not against losing the disk. Admins must copy `/srv/virelo/backups/restic` and the restic password elsewhere themselves. | Not yet scheduled |
| No UI or endpoint to create API keys | API key authentication exists in the backend, but keys cannot be issued through Virelo yet. | Not yet scheduled |
| No tagged releases | Updates follow the `main` branch. | Release process to be defined |

## Checked and clean

- No payment, plan, credit or subscription code or database tables exist in
  `backend/` or the front-ends.
- Virelo's own code calls no external account, licence or telemetry
  endpoint, and the bundled components' usage reporting is switched off.
  The only outbound calls are listed in [FOSS_POLICY.md](FOSS_POLICY.md).
