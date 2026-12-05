# API key security

Virelo API keys let programs act for a user: scripts, IDE extensions, coding agents and SDKs. This page
covers how keys are made, stored, limited and revoked, and how to handle them safely.

## Two kinds of key

| Kind | Works on | Use it for |
| --- | --- | --- |
| **Models only** (`inference`) | the model gateway only: `/v1/*` and `/anthropic/*` ([MODEL_GATEWAY.md](MODEL_GATEWAY.md)) | IDEs, coding agents, anything that only needs a model |
| **Full API** (`api`) | the whole Virelo API under `/api`, the MCP endpoint, and the gateway | your own scripts and automations |

A models-only key cannot read files, conversations, knowledge bases, settings or anything else under `/api`; the
API refuses it as if it were no key at all. An IDE extension or agent therefore never needs a full key. If one
leaks, the worst outcome is someone using the models on your account's token allowance until you revoke it.

Either kind acts as the user who created it, with that user's quotas. A full key sees the same workspaces and has
the same roles as its user. Neither kind can create, list or revoke keys: only a signed-in browser session can.
Administrators must have two-factor authentication before they can create keys.

## How keys are made and stored

- A key is `vk_` followed by 43 random URL-safe characters: 256 bits from Python's `secrets` module, which uses
  the operating system's cryptographic random source.
- Only its SHA-256 hash and its first characters (to recognise it in the list) are stored. The key is shown once,
  when it is created, and cannot be recovered afterwards.
- Creating and revoking keys are recorded in the audit log, with the key's kind and expiry.
- A user can have at most 25 active keys.

## Limiting a key

When you create a key in **Settings → API keys** you can give it:

| Limit | Effect |
| --- | --- |
| Expiry (7, 30, 90 or 365 days) | refused everywhere after that moment |
| Models | only these aliases (e.g. only `virelo-coder` and `virelo-autocomplete`); others answer 404 |
| Endpoints | only these protocols (e.g. only Anthropic Messages); others answer 403 |
| Requests per minute | 429 with `Retry-After` beyond it |
| Tokens per day | 429 once the key has used that many tokens since midnight UTC |

The account's own daily token allowance (admin console → Quotas) applies on top of these limits.

Give each tool its own key, with an expiry and only the models it needs. For an autocomplete extension, allow
only `virelo-autocomplete` and the *Autocomplete* endpoint. For a coding agent, allow `virelo-coder` and the
protocol it speaks.

## Revoking

Revoke a key in **Settings → API keys**. The gateway caches key lookups for at most five seconds, so a revoked
or expired key stops working within five seconds everywhere.

All of a user's keys are revoked automatically when:

- the password is **reset** through "Forgot password" (the reset assumes the account may be compromised);
- an administrator suspends the account;
- the account is deleted.

Changing your password while signed in, and signing out your other sessions, leave keys working: revoke them
yourself if you suspect a leak.

## Seeing what a key does

Every gateway request is recorded with the key that made it: endpoint, model, status, tokens, timing and the
client's `User-Agent`. Prompts and outputs are never recorded. **Last used** in Settings shows when each key was
last used (accurate to a minute). Administrators see per-model usage in the admin console's **Model gateway**
page.

## Handling keys safely

- Keep keys in your operating system's keychain or a secrets manager, not in a repository, a shared shell
  history or a project's `.env` that is committed.
- Put keys in an environment variable or the client's secret setting rather than on the command line, where other
  users of the machine can see them in the process list.
- Use HTTPS. Over plain HTTP anyone on the network path can read the key.
- If a key may have leaked (pasted into a chat, pushed to a repository, on a lost laptop), revoke it at once and
  create a new one. Its log records show what it was used for.

## For administrators

- Keys are hashed with SHA-256, without a salt. That is appropriate for 256-bit random secrets, which cannot be
  guessed; it is not suitable for passwords, which Virelo hashes with Argon2id.
- The request log is protected by row-level security: users read their own records, administrators all records,
  and only the gateway writes. It is pruned after `VIRELO_GATEWAY_LOG_DAYS` (default 30).
- Gateway metrics (`gateway:8100/metrics`) and Traefik's metrics are on internal ports that are not routed
  publicly.
