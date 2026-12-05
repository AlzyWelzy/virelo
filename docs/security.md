# Security model

This describes the protections built in M1, and their known limits. To
report a vulnerability, see [SECURITY.md](../SECURITY.md).

## Network exposure

- Every container port binds to `127.0.0.1`. The only entry point is
  Traefik on `127.0.0.1:8080`. Put a Cloudflare Tunnel or a TLS-terminating
  reverse proxy in front of it; do not expose port 8080 directly.
- Postgres, Valkey, SeaweedFS, Temporal, the model server, Prometheus and
  Loki have no route through Traefik and are reachable only on the internal
  Docker networks.
- Traefik (for routing) and Grafana Alloy (for container logs) read Docker
  through `docker-socket-proxy`, which allows only read access to
  containers and networks (`POST=0`), on a network marked `internal`.
  Neither mounts the Docker socket itself. The socket proxy is the only
  container that can see the socket: node-exporter reads the host
  filesystem read-only for disk metrics, but runs as `nobody` and has the
  host's `/run` (where `docker.sock` lives) masked by an empty tmpfs.
- `/api/metrics` refuses any request that came through the proxy (one that
  carries `X-Forwarded-For`), so metrics are visible only to Prometheus.
- Outbound connections to addresses that users or agents choose (web pages,
  webhooks, Hub indexes, social servers, sign-in providers, external AI
  providers) leave through the [egress proxy](#egress-proxy), which is not on
  any network with internal services.

## Accounts and sessions

- **Passwords** are hashed with argon2id (argon2-cffi defaults, the RFC 9106
  low-memory profile) and rehashed at login when the parameters change.
  Length 10 to 256 characters; a few very common passwords are refused.
- **Sign-in** gives the same error for an unknown email and a wrong password,
  and spends comparable time on both. Sign-up and password reset do not
  reveal whether an email has an account.
- **Sessions** use a random 256-bit token in the `virelo_session` cookie:
  `HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure` when the public URL is
  `https://`. Only the SHA-256 hash of the token is stored. Sessions last 14
  days. Users can see their sessions and revoke all
  others. Changing a password ends the other sessions; a password reset,
  suspension or MFA reset ends all of them.
- **Email links** (verification 48 hours, password reset 1 hour, account
  setup 7 days) are single-use random tokens, stored hashed.
- **API keys** (`Authorization: Bearer vk_...`) are stored as SHA-256
  hashes; revoked keys and keys of inactive users are refused. A request with a valid key counts as
  MFA-verified, because the key is the credential. API keys cannot open
  `/admin` or `/ops`, which require a browser session. Users create, list
  and revoke their own keys under **Settings → API keys**
  (`GET/POST /api/auth/api-keys`, `DELETE /api/auth/api-keys/{id}`); a key's
  secret is shown once, when it is created.
- **Cross-site requests:** state-changing requests that use the session
  cookie must carry an `Origin` matching the public URL (or, without
  `Origin`, a same-origin `Sec-Fetch-Site`). Others get `403`.

## Two-factor authentication

- TOTP (RFC 6238): 6 digits, 30-second steps, one step of clock drift
  allowed. Works with any authenticator app.
- The TOTP secret is stored encrypted (purpose `totp:<user id>`, see below).
- After the password, a session is "MFA pending" until the code is entered;
  it cannot use the API until then.
- **Mandatory for administrators.** The admin API refuses superadmins
  without TOTP, and they cannot disable it. Another administrator can reset
  it for them.

## Forward-auth for /admin and /ops

Traefik sends every request for `/admin`, `/ops/grafana`, `/ops/temporal`
and `/ops/traefik` to `/api/internal/forward-auth/superadmin` first. It
passes only if the browser session belongs to an active superadmin with
TOTP enabled who completed MFA in that session. Otherwise browsers are
redirected to sign in (or to enrol MFA) and other clients get `401`.
Grafana's own login form is disabled; it trusts the `X-Virelo-User-Email`
header that only the forward-auth response sets.

The admin API (`/api/admin/*`) checks the same conditions itself, so it
does not rely on the proxy.

## Least-privilege configuration

`/srv/virelo/config/virelo.env` holds every generated password, but no
container loads it whole. `compose.yaml` passes each service only the
values it uses:

- **api and worker** get the public URL, sign-up mode, session secret,
  initial admin email, GPU count and a database URL for the restricted
  `virelo_app` role. They do not receive the Postgres owner password, the
  Grafana admin password or the object storage keys.
- **migrate**, the one-off job that applies migrations and grants before the
  API starts, is the only container that gets the database owner
  credentials (and the `virelo_app` password it sets).

So code running inside the API or worker can only use the database as
`virelo_app`, which is bound by row-level security.

## Workspace isolation: row-level security

The API and worker connect to Postgres as `virelo_app`, a role with
`NOSUPERUSER NOBYPASSRLS` that does not own the tables. Each unit of work
is one transaction that first sets two transaction-local settings:

- `virelo.user_id`: the signed-in user;
- `virelo.is_admin`: `on` only for verified superadmin actions and internal
  jobs.

Row-level security policies on `workspaces`, `workspace_members`,
`conversations`, `messages` and `runs` use these settings:

- members (any role) can read their workspace's rows;
- owners, admins and members can write; viewers cannot;
- only owners and admins can change membership, and only owners can delete
  a workspace;
- with no user set, nothing is visible.

So a missing or wrong permission check in the API still cannot read or
change another workspace's data. `tests/sql/rls_isolation.sql` checks
this, and the CI workflow runs it against a freshly migrated database.

## Encryption of stored secrets

Secrets kept in the database (TOTP seeds, email passwords and API keys,
other stored settings) are encrypted by the application before they are
written:

- AES-256-GCM with a random 96-bit nonce; the purpose string is bound as
  associated data.
- A separate key per purpose (for example `totp:<user id>` or
  `setting:email`), derived with HKDF-SHA256 from the installation master
  key. A key for one purpose cannot decrypt another.
- The master key is 32 random bytes in `/srv/virelo/secrets/master.key`,
  outside the database. The directory is `root:10001`, mode `0750`; only
  the application containers' group can read it.
- Key rotation: add `master.key.<n>`; new data uses the highest version and
  older versions stay readable.

A database dump alone does not reveal these secrets. Backups contain both
the database and the master key, so they are themselves encrypted with
restic, using a password kept only by root (`secrets/restic.password`,
mode `0600`).

## Agent and tool limits

Limits are enforced in code, not in the prompt:

- per turn: 16 model requests, 12 tool calls, 4,096 output tokens;
- per user: concurrent runs and daily tokens (admin-set quotas);
- `calculate` parses expressions into an AST and evaluates only numbers,
  arithmetic operators and a fixed list of math functions; it never calls
  `eval`, and caps expression length, exponent and factorial size.

### SSRF guard in fetch_url

The chat agent can fetch web pages. A prompt-injected page must not be able
to make Virelo read its own internal services, so `fetch_url`:

- only allows `http` and `https`;
- resolves the host and refuses it unless **every** address is public
  (globally routable, not private, loopback, link-local, multicast or
  reserved; IPv4-mapped IPv6 addresses are unwrapped first);
- pins each connection to the exact address it checked: a custom httpcore
  network backend resolves and checks the host at connection time, then
  dials that IP, so a DNS-rebinding answer cannot switch it to an internal
  address; TLS still verifies the original host name;
- follows at most 5 redirects itself, and each new target goes through the
  same check, so a redirect to an internal address is refused;
- ignores proxy environment variables, refuses Unix sockets, and caps time
  (15 s), size (2 MB read, 20,000 characters returned) and content type
  (text, JSON, XML, JavaScript).

Unit tests (`backend/tests/unit/test_tools.py`) cover DNS rebinding and
redirects to internal addresses. The agent's instructions also tell the
model to treat fetched text as untrusted data.

The same guarded connection code serves every outbound request whose
address a user, an agent or an outside server can influence: `fetch_url` and
the agents' HTTP tool, outgoing and alert webhooks, automation HTTP steps,
Hub indexes and packages, link previews and social servers, OpenID Connect
providers, GitHub, and external AI providers. Outgoing webhooks and
automation steps may also reach hosts on the operator's own LAN (RFC 1918
addresses that are not Virelo's own networks), over `http://` too.

### Egress proxy

Those connections do not leave from the api or worker container directly.
After the checks above, the guarded connection asks **`virelo-egress`** (the
`egress` service, built from the backend image) for a tunnel to the exact
address it checked (`CONNECT 203.0.113.7:443`). The proxy:

- runs in its own container, attached only to the internet-facing `egress`
  network and to `outbound`, an internal network it shares with the api and
  the worker. It is **not on the `backend` network**, so it cannot resolve or
  reach the database, Valkey, Temporal, the model servers or any other
  internal service, even if an address check were wrong;
- checks the address again: public addresses, and private LAN addresses
  unless `VIRELO_EGRESS_ALLOW_LAN=false`; never loopback, link-local, cloud
  metadata, reserved or special ranges, its own networks, or the networks in
  `VIRELO_EGRESS_BLOCKED_NETS` (default `172.16.0.0/12`, where Docker puts
  Virelo's networks, so the host's own addresses on them are refused too);
- accepts only `CONNECT` (and `GET /health`), does not look inside https
  connections (TLS runs end to end and still verifies the host name), and
  logs destination, bytes and duration per connection
  (`./infrastructure/install/stack.sh logs egress`);
- runs as an unprivileged user with a read-only root filesystem, no
  capabilities and a 256 MB memory limit, and is health-checked and
  restarted by the self-healing checks like the other services.

The client side fails closed: when `VIRELO_EGRESS_PROXY` is set (it is, in
`compose.yaml`) and the proxy cannot be reached, the request fails instead
of going direct. Two kinds of connection go direct on purpose: hosts an
administrator explicitly allowed as private (a local Mastodon or model
server, by name), and traffic Virelo itself directs at fixed services (model
downloads from Hugging Face, the language model, internal APIs).

If your server has a LAN address that should not be reachable from
webhooks (the server's own `192.168.x.y`, for example), add it to
`VIRELO_EGRESS_BLOCKED_NETS` in `virelo.env`, e.g.
`VIRELO_EGRESS_BLOCKED_NETS=172.16.0.0/12,192.168.1.10/32`, then
`./infrastructure/install/stack.sh up egress`. Unit tests:
`backend/tests/unit/test_egress.py`.

## Rate limits

Fixed-window counters in Valkey; exceeding one returns `429`.

| Action | Limit |
| --- | --- |
| Sign-up | 5 per hour per IP |
| Email verification | 20 per hour per IP |
| Sign-in | 30 attempts per 10 minutes per IP; failed attempts: 10 per 10 minutes per email address and IP, and 50 per 10 minutes per email address from anywhere |
| Changing the password, turning off the authenticator app | 10 per 10 minutes per user |
| MFA code at sign-in | 8 per 10 minutes per user |
| Enabling MFA | 10 per 10 minutes per user |
| Forgot password | 5 per hour per IP |
| Password reset | 10 per hour per IP |

Failed sign-ins are counted per email address *and* client IP, so someone on
another network can't lock an account's owner out by guessing; the per-address
ceiling of 50 stops slow guessing spread over many networks (and is the most
an attacker can block for 10 minutes). A successful sign-in doesn't add to
either count.

The client IP is taken from `CF-Connecting-IP`, then `X-Real-IP`, then the
connection; the same address is used for every limit and in the audit log. See
the limitation below if you do not use Cloudflare.

## HTTP headers

The API sets `X-Content-Type-Options: nosniff`, `Referrer-Policy:
same-origin`, and `Cache-Control: no-store` on `/api` responses. The
front-ends do not send the `X-Powered-By` header.

## Containers

- Virelo's backend runs as UID 10001 and the web and admin apps as UID
  1001, not as root.
- Most services have memory limits; container logs rotate.
- gVisor is installed for the planned code sandboxes (M5); nothing runs in
  it yet.

## Audit log

Sign-ins and failed sign-ins, MFA events, password changes and resets,
sign-ups, administrator changes to users and settings, and workspace and
membership changes
are written to `audit_log` with the actor, target and client IP. View it in
the admin console.

## No telemetry

Virelo's code sends nothing to the project or anyone else. Usage reporting
of bundled components (including Grafana Alloy, started with
`--disable-reporting`) and Grafana's Gravatar, external snapshot and news
feed features are switched off; see [FOSS_POLICY.md](../FOSS_POLICY.md).

## Known limitations

These are open and tracked:

1. **Direct outbound traffic.** The api and the worker are still on the
   `backend` network, which has internet access, for traffic that does not
   take user-chosen addresses (model downloads, see above). User-chosen
   addresses go through the [egress proxy](#egress-proxy). Code sandboxes
   whose project allows the internet use the `egress` network directly.
2. **Client IP behind other proxies.** Traefik passes a client-supplied
   `CF-Connecting-IP` header through. Behind Cloudflare this is safe,
   because Cloudflare overwrites it. Behind any other reverse proxy, a
   client can set it to dodge per-IP rate limits (per-email and per-user
   limits still apply). Configure your proxy to remove `CF-Connecting-IP`
   and set `X-Real-IP` to the real client address; see
   [cloudflare-tunnel.md](cloudflare-tunnel.md#other-reverse-proxies).
3. **Backups are local.** See [operations.md](operations.md#backups).
