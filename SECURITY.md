# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub:

1. Go to https://github.com/AlzyWelzy/virelo
2. Open the **Security** tab.
3. Click **Report a vulnerability** and fill in the form.

Do not open a public issue, pull request or discussion for a vulnerability.

Helpful details:

- the affected version (git commit) and component (installer, API, web app,
  admin console, a specific service in `compose.yaml`);
- steps to reproduce, or a proof of concept;
- what an attacker gains, and what they need first (an account? an admin
  account? network access to the host?);
- whether the problem is in Virelo's code or in a third-party component.

## What happens next

- We aim to acknowledge a report within 7 days.
- We will confirm the problem, agree a fix and a disclosure date with you,
  and keep you informed through the private advisory.
- Once a fix is available we publish a GitHub security advisory and credit
  you, unless you prefer not to be named.
- Virelo is maintained by volunteers. These are goals, not guarantees.

## Supported versions

Virelo has not had a release yet. Security fixes go to the `main` branch.
Self-hosters update with `sudo ./update.sh`. Once releases start, this
section will list which are supported. Release images are signed with
cosign and verified by the installer before use
([docs/RELEASES.md](docs/RELEASES.md)).

## Scope

In scope: code in this repository, the installer and operations scripts, and
the default configuration in `compose.yaml` and `infrastructure/`.

Out of scope, please report upstream instead: vulnerabilities in third-party
components themselves (Traefik, Postgres, Temporal, Grafana, vLLM and others;
see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)). If Virelo's
configuration of such a component is what makes it exploitable, that is in
scope.

Things that are not vulnerabilities on their own:

- Model output that is wrong or offensive, unless it lets the model bypass a
  permission enforced in code (for example, reaching an internal address
  through `fetch_url`, which would be in scope).
- Problems that need root on the host, membership of the `docker` group, or
  read access to `/srv/virelo/secrets`: these are already full control.
- Missing hardening on a deployment that ignores the documentation, such as
  publishing port 8080 directly to the internet without TLS.

## Security model

How Virelo protects data (row-level security, encryption at rest, MFA,
forward-auth, SSRF guard, rate limits) is described in
[docs/security.md](docs/security.md).
