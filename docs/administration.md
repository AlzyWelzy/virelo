# Administration

Administrators ("superadmins") manage one Virelo installation: who can sign
up, per-user quotas, outgoing email, and the operator tools under `/ops`.
There is no central Virelo account; everything here is local to your
server.

Administrators must have TOTP two-factor authentication enabled. Until they
do, the admin API refuses them and `/admin` and `/ops` redirect them to
**Settings → Security**. Administrators cannot switch MFA off for
themselves.

## The admin console

Open `/admin`. Sections:

| Section | What it does |
| --- | --- |
| Overview | Users by status, workspaces, conversations, runs and tokens in the last 24 hours, email problems, health of each service, live GPU figures |
| Users | Search and filter users; approve, reject, suspend, reactivate, make or revoke administrator, reset two-factor authentication; invite users; edit quotas |
| Runs | Recent chat runs: status, user, model, token usage, duration, Temporal workflow id |
| Audit log | Security-relevant events, filterable by action prefix (for example `auth.` or `admin.`) |
| Email | Provider settings, test message, outbox with resend |
| Sign-up | Registration mode |

Every change made here is written to the audit log.

## Creating administrators

The installer creates the first one from `--admin-email`. From the command
line, at any time:

```sh
./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email admin@example.com --name "Ada Admin"
```

`admin ensure` creates the account as an active superadmin, or promotes and
activates an existing account. If the account has no password yet, it
issues a one-time setup link (valid 7 days) and queues it as an email.
When an email provider is configured, the link is only emailed; when none
is, or with `--show-link`, it is also printed. If the account already has
a password, it only promotes it.

In the console: **Users → (user) → Make administrator**, or **Invite user**
with the administrator option.

## Sign-up modes

Choose under **Sign-up**. The default comes from `VIRELO_SIGNUP_MODE` in
`/srv/virelo/config/virelo.env` (`approval` at install); the console
setting overrides it. Changing the mode does not affect existing accounts.

| Mode | What happens |
| --- | --- |
| `approval` (default) | Anyone can request an account. After they confirm their email address, the account waits as **Pending approval** and every active administrator gets an email. An administrator approves or rejects it under **Users**; approved users are emailed. |
| `open` | Anyone who confirms their email address gets an active account at once. `doctor.sh` warns about this mode. |
| `invite` | The public sign-up form is refused. Administrators use **Users → Invite user**; the invitee gets an active account and a one-time link (valid 7 days) to choose a password. The link is also shown to the administrator. |

Sign-up confirmation needs working email. Until email is configured, you
can still approve accounts that are waiting for email confirmation, or
invite people and hand them the setup link yourself.

## Managing users

| Action | Effect |
| --- | --- |
| Approve | Activates a pending, unverified or previously rejected account and emails the user |
| Reject | Marks the request rejected; the user cannot sign in |
| Suspend | Blocks sign-in and ends all of the user's sessions |
| Reactivate | Re-enables a suspended account |
| Make administrator / Revoke administrator | Grants or removes superadmin rights |
| Reset two-factor authentication | Removes the user's TOTP secret and ends their sessions; they enrol again at next sign-in |

You cannot suspend, reject, revoke admin rights from, or reset MFA for
your own account.

## Quotas

Quotas keep a shared server fair. They are limits, not prices. Set them per
user under **Users → Edit quotas**. Leave a field empty to use the
default.

| Quota | Default | Enforced |
| --- | --- | --- |
| Concurrent runs (`max_concurrent_runs`) | 3 | When a message is sent; extra requests get HTTP 429 |
| Daily tokens (`daily_tokens`) | No limit | Input + output tokens over the last 24 hours, checked when a message is sent |
| Owned workspaces (`max_workspaces`) | 20 | When a workspace is created |

Every chat turn is also limited to 16 model requests, 12 tool calls and
4,096 output tokens. These are code defaults (`backend/src/virelo/config.py`)
and are not configurable through `virelo.env`.

## Email

Virelo sends email for account confirmation, approval notices, invitations,
password resets and administrator setup. Every message goes to an outbox
first, then a Temporal `SendEmail` workflow delivers it.

Supported providers:

| Provider | `--provider` | Needs |
| --- | --- | --- |
| Any SMTP server (including Office 365) | `smtp` | host, port, security (`starttls`, `ssl` or `none`), username, password |
| Amazon SES (SMTP interface) | `ses_smtp` | your SES SMTP endpoint, port 587 with `starttls`, SES SMTP username and password |
| Resend (HTTP API) | `resend` | API key; the from address must be on a domain verified with Resend |
| Brevo (HTTP API) | `brevo` | API key; the from address must be a sender verified with Brevo |

### In the admin console

**Email**: choose the provider, fill in the fields, save, then **Send
test**. Saved passwords and API keys are never shown again; leave the field
blank to keep the stored one.

### From the command line

`virelo-cli email set` reads the password or API key from standard input,
never from an argument, so it does not end up in your shell history or the
process list. Use `exec -T` so standard input reaches the container.

```sh
# SMTP
read -rs SMTP_PASSWORD
printf '%s\n' "$SMTP_PASSWORD" | ./infrastructure/install/stack.sh exec -T api \
  virelo-cli email set --provider smtp --from-address virelo@example.com --from-name Virelo \
  --host smtp.example.com --port 587 --security starttls --username virelo@example.com --secret-stdin
unset SMTP_PASSWORD

# Resend or Brevo: the API key goes on standard input
read -rs EMAIL_API_KEY
printf '%s\n' "$EMAIL_API_KEY" | ./infrastructure/install/stack.sh exec -T api \
  virelo-cli email set --provider resend --from-address virelo@example.com --secret-stdin
unset EMAIL_API_KEY

# Send a test message with the stored settings
./infrastructure/install/stack.sh exec api virelo-cli email test --to you@example.com
```

Without `--secret-stdin`, `email set` changes the other settings and keeps
the stored secret.

### Outbox

**Email → Outbox** lists every message with its status:

| Status | Meaning |
| --- | --- |
| `queued` | Waiting for delivery |
| `sent` | Accepted by the provider |
| `failed` | The last attempt failed (the error is shown). Delivery is retried up to 8 times with growing delays, up to an hour apart. |
| `not_configured` | No provider was set when delivery was attempted. Configure one, then **Resend**. |

Passwords and API keys for email are stored encrypted in the database (see
[security.md](security.md#encryption-of-stored-secrets)).

## Locked-out administrators

**Lost authenticator, another administrator exists:** they use **Users →
Reset two-factor authentication** on your account.

**Lost authenticator, no other administrator:** clear the TOTP secret
directly in the database, then sign in and enrol again:

```sh
./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -c \
  "UPDATE users SET totp_enabled = false, totp_secret_enc = NULL WHERE lower(email) = lower('admin@example.com');"
```

**Forgotten password:** use **Forgot password** on the sign-in page (needs
working email). Without email, clear the password and issue a new setup
link:

```sh
./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -c \
  "UPDATE users SET password_hash = NULL WHERE lower(email) = lower('admin@example.com');"
./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email admin@example.com --show-link
```

These commands need shell access to the server, which is already full
control of the installation.

## Not available yet

- Creating API keys: the backend accepts `Authorization: Bearer vk_...`
  keys, but there is no endpoint or page to issue them yet.
- OIDC single sign-on (planned, M7).
- Bring-your-own external AI API keys (planned, M7, off by default).
