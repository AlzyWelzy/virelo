# Identity: single sign-on, passkeys and account security

Virelo has built-in accounts (email + password, email verification, TOTP).
On top of that, this feature adds:

- **Single sign-on** with Google, Microsoft (Entra ID), GitHub, or any
  OpenID Connect provider (Keycloak, Authentik, Authelia, Zitadel, Okta,
  Auth0 and others). All providers are **off by default**; a superadmin
  configures them in the admin console. Nothing is contacted until then.
- **Passkeys** (WebAuthn): sign in without a password, or use a passkey as
  the second factor. A passkey satisfies the MFA requirement for
  administrators.
- **Settings pages** for passkeys, connected accounts, sessions and API keys.

There is no central account and no external identity service: every
installation keeps its own users. Identity providers are optional
integrations that you register yourself.

## For operators

### Add a sign-in provider

1. Sign in to the admin console as a superadmin and open
   **Sign-in providers** (`/admin/identity`).
2. Choose **Add provider** and pick the type. The short name (for example
   `google`) becomes part of the callback URL.
3. Register an OAuth / OIDC client at the provider (see below) with this
   **callback (redirect) URL**, shown on the provider's card:

   ```text
   <VIRELO_PUBLIC_URL>/api/auth/sso/<short name>/callback
   ```

4. Enter the client ID and client secret, and optionally the allowed email
   domains. Decide whether the provider may **match existing accounts by
   email** (see "How accounts are matched"). Save, then **Enable**.
   "Continue with …" now appears on the sign-in page.
5. For OpenID Connect and Microsoft, **Test discovery** fetches the
   provider's discovery document to check the issuer or tenant.

| Provider | Where to create the client | Notes |
| --- | --- | --- |
| Google | Google Cloud console → APIs & Services → Credentials → OAuth client ID ("Web application") | Scopes `openid email profile`. Google says whether the email is verified. Matches existing accounts by email by default. |
| Microsoft | Microsoft Entra admin center → App registrations → New registration (Web), then Certificates & secrets | Tenant: your tenant ID or domain (single organisation), `organizations` (any work/school account), `common` or `consumers`. See "Microsoft and verified emails" below. Does not match existing accounts by email unless you turn it on. |
| GitHub | GitHub → Settings → Developer settings → OAuth Apps | Uses the primary email address, and only if GitHub has verified it. Matches existing accounts by email by default. |
| OpenID Connect | Your provider's client/application settings (confidential client, authorization-code flow) | Enter the **issuer** URL; discovery is read from `<issuer>/.well-known/openid-configuration`. Does not match existing accounts by email unless you turn it on. |

Requirements and limits:

- **Public https only.** Every provider URL must be `https://` and must
  resolve to a public address. Requests go through the same SSRF guard as
  the agent's web tools, so a provider on `localhost`, a private LAN
  address or a Docker-internal name is refused. A self-hosted Keycloak or
  Authentik must be reachable at a public https address.
- The client secret is stored encrypted (AES-256-GCM, purpose
  `idp:<provider id>`), is never returned by the API or shown again, and is
  never logged. Leave the field blank when editing to keep it.
- Every change is recorded in the audit log (`admin.idp_create`,
  `admin.idp_update` with the names of the changed fields,
  `admin.idp_delete`).
- Deleting a provider disconnects every account linked to it. People who
  only signed in that way can use "Forgot password" to set a password.
- Connected accounts are tied to the **issuer** that signed them in (for
  Microsoft the issuer names the tenant). Changing a provider's issuer or
  tenant, or its client ID at a provider that gives each client its own
  user IDs, means existing connections no longer match: those people sign
  in another way and connect again. The admin form warns before you save.

### How accounts are matched

When someone returns from a provider:

1. If that provider account (provider + issuer + subject) is already
   linked, its Virelo account signs in.
2. Otherwise, if a Virelo account has the same email address, the provider
   account is linked to it and signs in **only if all of these hold**:
   - the provider is set to **match existing accounts by email** (on by
     default for Google and GitHub, which verify addresses themselves; off
     by default for Microsoft and generic OpenID Connect);
   - the provider **verified** the address;
   - the account is **not an administrator** (administrators connect
     providers from Settings);
   - the account has no *other* account from the same provider linked
     (otherwise `email_conflict`);
   - the account's own address was confirmed, or it is still waiting for
     that confirmation (see below).

   Otherwise sign-in is refused with `account_exists`: the owner signs in
   with their password or a passkey and connects the provider under
   Settings → Connected accounts. When an account is linked this way, its
   owner is **emailed**.

   If the account was still waiting for its email confirmation (someone
   signed up with the address but never clicked the link), the provider has
   now proved who owns the address. Everything the creator could still use
   is removed before linking: password, sessions, pending email links, API
   keys (revoked), authenticator app, passkeys and other connected accounts.
   An account that is in use but whose address was never confirmed (for
   example one an administrator approved directly) is not taken over: it
   gets `account_exists`.
3. Otherwise a new account is created according to the installation's
   **sign-up mode**: *open* → active immediately; *approval* → waits for an
   administrator (administrators are emailed); *invitation only* → refused.
   A provider that didn't verify the email can't create an account.

Then the usual checks apply: pending, suspended and rejected accounts can't
sign in, and **two-factor authentication still applies**: an account with
an authenticator app or a passkey must complete that step after single
sign-on. An identity provider counts as one factor.

**Allowed email domains.** If you list domains, only addresses the provider
verified, in exactly those domains (not subdomains), may sign in or link.
For **Google**, the account must also belong to one of those domains as a
Google Workspace organisation (the `hd` claim): a personal Google account
can carry a verified address at any domain, which says nothing about the
organisation still owning that mailbox. So consumer domains such as
`gmail.com` can't be listed for Google.

**Email addresses** from providers are used only if they are plain ASCII,
well-formed and at most 320 characters; anything else (including Unicode
look-alikes) is treated as no address. A subject longer than 255
characters fails the sign-in. Nothing is truncated.

### Microsoft and verified emails

Entra ID does not send an `email_verified` claim, and the `email` claim of
a multi-tenant app can be set by any tenant's administrator (the "nOAuth"
problem). Virelo therefore treats a Microsoft email as verified only when:

- the token carries the optional claim `xms_edov` = true (configure it in
  the app registration under *Token configuration → Add optional claim →
  ID → `xms_edov`*), or
- you tick **Treat email addresses from this provider as verified**. This is
  offered and accepted only for a **single-tenant** app (a tenant ID or
  domain). With `common`, `organizations`, `consumers` or no tenant the API
  refuses it (400), and it is ignored at sign-in whenever the provider
  publishes a multi-tenant issuer. The same option exists for generic
  OpenID Connect providers you run yourself; Google and GitHub report
  verification themselves and don't offer it.

The `preferred_username` (UPN) is never used as an email address.

Without either, Microsoft accounts cannot create Virelo accounts or be
matched to existing accounts by email. Signed-in users can still
**connect** one from Settings, unless you set allowed email domains (which
only match verified addresses).

### Passkeys

- Passkeys are bound to the host name of `VIRELO_PUBLIC_URL` (the WebAuthn
  relying-party ID) and work only on that origin, over HTTPS (or
  `http://localhost`). **If you change the public host name, existing
  passkeys stop working**; users must add new ones.
- User verification (PIN, fingerprint, face) is required for every passkey
  ceremony, so a passkey alone is two factors. That is why it also
  satisfies the administrator MFA requirement for `/admin` and `/ops`.
- An administrator's **Reset two-factor authentication** action (Users page)
  now removes the user's passkeys as well as their authenticator app.
- Adding the **first** second factor (a passkey when there was no passkey
  and no authenticator app) signs out every other session of the account,
  as turning on the authenticator app does.
- No attestation is requested and no authenticator metadata service is
  contacted.

### Rate limits

| What | Limit |
| --- | --- |
| Starting SSO (`/sso/*/start`) | 30 per 10 minutes per IP |
| SSO callbacks | 30 per 10 minutes per IP |
| Linking an account | 20 per 10 minutes per user |
| Passkey sign-in (options + verify) | 30 per 10 minutes per IP |
| Passkey as second factor | 8 per 10 minutes per user (shared with TOTP) |
| Adding passkeys | 20 per 10 minutes per user; at most 20 passkeys |

### Security notes

- **Authorization-code flow with PKCE (S256), `state` and `nonce`.** The
  state, nonce and PKCE verifier are kept in Valkey for 10 minutes and can
  be used once. A short-lived `virelo_sso_<flow id>` cookie (HttpOnly,
  SameSite=Lax, path `/api/auth/sso`; one per flow, so sign-ins started in
  two tabs don't interfere) binds the flow to the browser that started it,
  so a callback URL opened in another browser is refused (login CSRF). The
  cookie is checked before the state is used up, so someone who only has
  the callback URL can't burn the real browser's flow either.
- **ID tokens** are verified locally: asymmetric signature against the
  provider's published keys (`none` and HMAC algorithms are refused),
  issuer, audience, authorized party, expiry (60 s clock skew) and nonce.
  Keys are cached for an hour and refetched (at most once a minute) when a
  new key ID appears.
- **Redirects** after sign-in only go to local paths: `next` must start with
  a single `/`, contain no control characters or backslashes (browsers
  drop tabs and newlines, so `/<TAB>/evil.example` would otherwise become
  `//evil.example`), have no scheme or host, and be at most 500
  characters. The API and the web app apply the same rule. Errors come back
  as a fixed code (`?sso_error=…`); provider error text is logged, never
  shown.
- **Provider responses** are read as a stream and cut off at 512 KiB, and
  every request to a provider must finish within 15 seconds in total.
- **Passkey challenges** are single-use and expire after 5 minutes. The
  signature counter is checked to detect cloned authenticators.
- Identity data is protected by row-level security: a user can only see
  and change their own linked identities and passkeys, even if an API check
  were missing. Sign-in looks up a linked identity before anyone is signed
  in through one narrow `SECURITY DEFINER` function that returns only the
  owning user's id (it uses a fixed `search_path = public, pg_temp` and a
  schema-qualified table).
- **Authenticator-app codes work once.** A code accepted for sign-in, turning
  the app on or off, or deleting the account can't be used again (kept in
  Valkey per user and time step for two minutes).
- **API keys can't change account security**: changing the password, turning
  off the authenticator app, managing passkeys and deleting the account need
  a browser session (403 otherwise). Changing the password and turning off the
  app are limited to 10 attempts per user per 10 minutes.
- **Suspending or rejecting** an account ends its sessions and revokes its API
  keys at once; reactivating it doesn't bring them back.
- **Resetting the password** (the emailed link, or an invitation's setup link)
  ends every session and revokes every API key of the account. The response
  says how many keys were revoked (`api_keys_revoked`) and the reset page tells
  the user to create new ones; the audit entry `auth.password_set` records it.
- **Failed sign-ins** are counted per email address and client IP (10 per 10
  minutes), with a ceiling of 50 per 10 minutes per address from anywhere, so
  someone guessing from another network can't lock the owner out. See
  [security.md](security.md#rate-limits).
- **Turning off the authenticator app and removing a passkey** are serialized
  per user (an advisory lock) and the administrator rule is checked again under
  it, so doing both at once can't leave an administrator without a second
  factor.
- **Emailed links stay with the recipient** once email can be sent: the admin
  outbox shows recipient, subject and status, and shows message bodies (which
  hold sign-in, verification and reset links) only while no email provider is
  configured, so administrators can pass links on by hand. The same applies to
  the setup link returned when an administrator invites a user (`setup_link`
  is `null` and `emailed` is `true` once a provider is configured). Audit
  entries never contain links or tokens.
- **Workspace invitations** can only be seen and accepted by an account that
  confirmed its address. An account an administrator approved before it was
  confirmed confirms it by using "Forgot password" (the reset link proves the
  address).
- **Workspace owners**: only an owner can change another owner's role or
  remove them, or make someone an owner; the database enforces this too
  (row-level security on `workspace_members`, migration `harden_identity_01`,
  checked by `tests/sql/rls_workspace_owners.sql`). Membership changes of one
  workspace are serialized, so a workspace always keeps an owner. Deleting a workspace also deletes its files
  and export archives from object storage.
- Signing up again with an address whose confirmation link has expired starts
  over with a new password and link; while the link is valid nothing changes.
- Two sign-ins racing to create the same account or link end in
  `email_conflict` (or `already_linked`) instead of a server error; adding
  a passkey that is registered to another account is a 409.

## For users

**Settings** (`/settings`) has these sections:

- **Authenticator app**: TOTP, as before. Administrators who have a passkey
  may turn the app off; otherwise they must keep it.
- **Passkeys**: add (your browser asks for your fingerprint, face, screen
  lock or security key), rename and delete. "Synced" passkeys live in a
  password manager such as iCloud Keychain or Google Password Manager.
- **Connected accounts**: connect or disconnect Google, Microsoft, GitHub or
  your organisation's sign-in. You can't remove your last way to sign in
  (password, connected account or passkey).
- **Active sessions** and **API keys** (create — the key is shown once —
  list and revoke).

Accounts created through single sign-on have no password. To add one, use
**Forgot password** on the sign-in page.

## API

All paths are under `/api`. State-changing requests made with the session
cookie must be same-origin (Origin check). Errors use `{"detail": …}`.

### Single sign-on (public)

| Method and path | Purpose |
| --- | --- |
| `GET /auth/sso/providers` | Enabled, fully configured providers: `[{slug, display_name, kind}]` |
| `GET /auth/sso/{slug}/start?next=/path` | 303 to the provider; sets the flow's `virelo_sso_<id>` binding cookie |
| `GET /auth/sso/{slug}/callback?code&state` | Provider returns here. 303 to `/login?next=…` on success (with the session cookie), or `/login?sso_error=<code>`; in link mode to `/settings?linked=<slug>` or `?link_error=<code>` |

`sso_error` codes: `expired`, `cancelled`, `sso_failed`,
`provider_unavailable`, `domain_not_allowed`, `idp_email_unverified`,
`account_exists` (an account has this address but may not be signed in to
by email: matching is off, it is an administrator, or its address was
never confirmed), `email_conflict`, `invite_only`, `pending_approval`,
`email_unverified`, `suspended`, `rejected`. `link_error` adds
`already_linked` and `not_signed_in`.

### Connected accounts (signed in)

| Method and path | Purpose |
| --- | --- |
| `GET /auth/identities` | `[{id, provider: {slug, display_name, kind} \| null, email, display_name, created_at, last_login_at}]` |
| `POST /auth/identities/link` `{provider: slug}` | `{url}`: send the browser there. Session only (not API keys). |
| `DELETE /auth/identities/{id}` | 204. 400 if it is the last way to sign in; 404 if not yours |

### Passkeys

| Method and path | Auth | Purpose |
| --- | --- | --- |
| `GET /auth/passkeys` | signed in | `[{id, name, backed_up, transports, created_at, last_used_at}]` |
| `POST /auth/passkeys/register/options` | browser session, MFA done | `{options}` for `navigator.credentials.create()` (JSON, base64url) |
| `POST /auth/passkeys/register/verify` `{credential, name}` | same session | 201 passkey. Also marks the session's MFA as done; if it is the account's first second factor, every other session is signed out. 409 if the passkey is already registered (to any account). |
| `PATCH /auth/passkeys/{id}` `{name}` | signed in | Rename; 404 if not yours |
| `DELETE /auth/passkeys/{id}` | signed in | 204. 400 for an administrator's last second factor or a last sign-in method |
| `POST /auth/passkeys/login/options` | none | `{flow_id, options}` (discoverable credentials, user verification required) |
| `POST /auth/passkeys/login/verify` `{flow_id, credential}` | none | Signs in (session with MFA done): `{"mfa_required": false}`; 403 with `{code}` for pending/suspended accounts |
| `POST /auth/passkeys/mfa/options` | session waiting for MFA | `{options}` limited to the user's passkeys |
| `POST /auth/passkeys/mfa/verify` `{credential}` | same session | `{"ok": true}`; the session's MFA is done |

`credential` is the JSON form of the `PublicKeyCredential`
(`PublicKeyCredential.toJSON()`): `id`, `rawId`, `type`, and `response`
fields base64url-encoded.

### Changes to existing endpoints

- `GET /auth/me` adds `mfa_methods` (`["totp", "passkey"]`, the enrolled
  second factors) and `has_password`.
- `POST /auth/login` returns `{"mfa_required": true}` when the account has
  TOTP **or a passkey**.
- `POST /auth/login/mfa` (TOTP) answers 400 `{code: "use_passkey"}` when the
  account's only second factor is a passkey. For an account with no second
  factor it still answers `{"ok": true}` but no longer marks the session as
  MFA-verified (nothing was verified).
- `POST /auth/mfa/totp/disable` is allowed for administrators who have a
  passkey.
- `POST /auth/passkeys/reauth/options` returns a passkey challenge for the
  current, fully signed-in browser session, to confirm account deletion
  (`POST /account/deletion` with `passkey`) without a password.
- The superadmin gate (admin APIs, `/admin`, `/ops/*` forward-auth) accepts
  a passkey as the administrator's second factor. It now applies to API
  keys too: a superadmin's API key reaches the admin APIs only while the
  owner has an authenticator app or a passkey (403 `mfa_setup_required`
  otherwise).
- `POST /auth/api-keys` answers 403 `{code: "mfa_setup_required"}` for a
  superadmin without a second factor, or whose session hasn't completed it.
- `POST /admin/users/{id}/reset-mfa` also deletes the user's passkeys.

### Administration (superadmin with MFA)

| Method and path | Purpose |
| --- | --- |
| `GET /admin/identity-providers` | List, including `client_secret_set`, `redirect_uri`, `usable`, `linked_users` |
| `POST /admin/identity-providers` | Create (`kind`, `slug`, `display_name`, `client_id`, `client_secret`, `issuer`, `tenant`, `scopes`, `allowed_domains`, `trust_email`, `match_by_email`, `enabled`). Disabled unless `enabled` is true; enabling needs the client ID and secret (400 otherwise). `match_by_email` defaults to true for Google and GitHub, false for Microsoft and OIDC. `trust_email` is refused (400) unless the kind is `oidc`, or `microsoft` with a tenant other than empty / `common` / `organizations` / `consumers`. |
| `PATCH /admin/identity-providers/{id}` | Partial update, same rules (e.g. switching a trusted Microsoft provider to `common` without clearing `trust_email` is a 400). `client_secret` omitted or null keeps the stored secret. |
| `DELETE /admin/identity-providers/{id}` | 204; unlinks its identities |
| `POST /admin/identity-providers/{id}/test` | Fetch the discovery document: `{ok, issuer, authorization_endpoint, token_endpoint}` or 400 with a reason |

## Data

Migration `auth_01` adds three tables, each with row-level security:

| Table | Contents | Policies |
| --- | --- | --- |
| `identity_providers` | Provider configuration (incl. `trust_email`, `match_by_email`); `client_secret_enc` encrypted | Read: enabled rows for everyone, all rows for administrators. Write: administrators only. |
| `user_identities` | Linked provider accounts: provider, issuer, subject, email, verified flag | Owner or administrator only. Unique (provider, issuer, subject). |
| `passkeys` | Credential id, COSE public key, signature counter, name, transports, synced flag | Owner or administrator only. Unique credential id. |

and the function `app_identity_user(provider, issuer, subject)` (SECURITY
DEFINER, `search_path = public, pg_temp`, executable by `virelo_app` only). `tests/sql/rls_auth.sql` checks the policies.
