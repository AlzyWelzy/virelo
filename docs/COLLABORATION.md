<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Collaboration and data management

This page covers comments, notifications, data export and import, account deletion, conversation
retention and file provenance. The first half is for operators. The second half is the API reference for
these features.

Everything here runs on your own server. Nothing is sent anywhere except the email you configure in the
admin console. There are no plans, credits or usage reports.

## For operators

### What users get

| Feature | Where | Who |
|---|---|---|
| Comment threads with @mentions | Chat (top bar button, and a "Comment" button under each message), Files (file preview, "Comments" tab), Knowledge (document view, "Comments" tab) | Members of the workspace read them. Owners, admins and members write them. Viewers read only. |
| Notifications | Bell in every page header, the `/notifications` page, preferences in Settings → Notifications | Every signed-in user, for themselves |
| Personal data export | Settings → Your data | Every user, for their own data |
| Workspace export and import | Workspace settings → Export and import | Workspace owners and admins |
| Conversation retention | Workspace settings → Retention | Everyone sees it. Owners and admins change it. |
| Account deletion | Settings → Delete account | Every user, for their own account |
| Immediate account deletion | Admin console → Account deletions | Superadmins |
| File provenance | Files → file preview → "Provenance" tab | Members of the workspace |

### Background work

These run on the existing Temporal worker. They need no new service and no configuration.

| Schedule or workflow | When | What it does |
|---|---|---|
| `virelo-notification-digest` (`NotificationDigest`) | Every 15 minutes | Groups each user's pending notification emails into one message and queues it in the email outbox. |
| `virelo-collab-daily` (`CollabDaily`) | 03:30 UTC daily | Applies each workspace's conversation retention, then expires exports older than 7 days and deletes their archives. Then it deletes run history older than the installation's history retention (90 days by default; see [administration.md](administration.md#data-retention)), aborts chunked uploads left unfinished for more than 24 hours (their stored parts and rows), finishes any missing file checksums, and removes knowledge documents whose file was deleted before deletion cascaded. |
| `AssetDigest` | After a chunked upload completes | Reads the stored file once and records its SHA-256 checksum, so completing a multi-GB upload doesn't hash the file inside the request. |
| `virelo-account-purge` (`AccountPurgeSweep`) | Hourly | Deletes accounts whose 7-day grace period has ended. |
| `PersonalExport` | On request | Builds a personal export archive. |
| `AccountPurge` | When a superadmin deletes an account immediately | Deletes one account now. |
| Job `workspace.export` | On request (queue `cpu-default`) | Builds a workspace archive. |
| Job `workspace.import` | On request (queue `cpu-default`) | Imports an archive into a workspace, then queues `knowledge.ingest` for each imported document. |

The worker creates the three schedules when it starts. If a schedule already exists, the worker updates it
to match the code. Overlapping runs are skipped. To pause one, use the Temporal UI or
`temporal schedule toggle --schedule-id virelo-collab-daily --pause`.

### Email

Notification email goes through the same outbox and provider as every other Virelo email (admin console →
Email). Mentions, replies and invitations are batched into at most one email per user every 15 minutes.
Two kinds of email go out at once:

- "Your export is ready"
- the account deletion confirmation

Users choose in-app and email delivery per notification type. "Finished jobs" is off by default.

### Storage

Export archives are written to the existing object storage, under `exports/<user id>/<export id>.zip`.
They are deleted after 7 days, or earlier when the user deletes them. Archives are streamed in 16 MB
multipart parts, so the worker never holds a whole archive in memory.

A personal export is not a workspace file. It can hold data from several workspaces, so it is tracked
in the `data_exports` table, which only its owner can read, and built by the `PersonalExport` workflow
rather than a job (jobs belong to a workspace). Workspace exports work the same way and are visible only
to the admin who asked for them, and only while they still manage that workspace.

Downloading needs two things: the owner's own session (or API key), and a link token from
`POST /exports/{id}/link` that expires after 15 minutes. A link on its own downloads nothing, so a link
that ends up in a browser history, proxy log or chat message is useless to anyone else.

Imports are read from a temporary file in the worker container, because ZIP needs random access. The
file is deleted when the import ends. Leave room in the worker's writable layer for the largest archive
you expect (at most the upload limit, 5 GB by default).

### Retention

When a workspace has retention set to N days, the daily run deletes conversations whose last activity is
more than N days old. Their messages, runs and comments go with them. The run skips:

- conversations that still have an answer running
- workspaces where retention is off, which is the default

The run deletes at most 2,000 conversations per workspace each day. Each run writes a
`retention.conversations_deleted` audit entry with the count.

### Account deletion

1. **Request.** The user types their email address and confirms who they are in one of three ways:
   - their password, plus their authenticator code if the authenticator app is on;
   - one of their passkeys (`POST /auth/passkeys/reauth/options`, then the answer as `passkey`; the
     challenge belongs to that browser session and works once; the passkey must verify the user, so it
     counts as both factors);
   - signing in again with a connected single sign-on account: for 5 minutes after such a sign-in that
     session can confirm without a password (the authenticator code is still needed if the app is on).

   Accounts without a password (passkey-only or single sign-on only) can therefore delete themselves.
   `GET /account/deletion` says which ways the session can use (`reauth`). Failed confirmations are audited
   as `account.deletion_reauth_failed`, with the method. Virelo then:
   - schedules the deletion for 7 days later
   - signs the user out everywhere and revokes their API keys
   - emails them
   - writes the audit entry `account.deletion_requested` (with `reauth`: `password`, `passkey` or `sso`)

   An API key cannot start a deletion.
2. **Grace period.** If the user signs in during the 7 days, the deletion is cancelled. With two-factor
   authentication on, the cancellation happens only after the code is entered, so a leaked password alone
   cannot cancel it. They see a notice, and Virelo writes the audit entry `account.deletion_cancelled`.
3. **Purge.** The hourly sweep, or a superadmin using "Delete now", removes the account:
   - **Workspaces only this user belongs to** are deleted, with their conversations, files and knowledge.
   - **Workspaces shared with others** are kept. If the user owned one, the earliest-joined admin becomes
     the owner. If there is no admin, the earliest member does, and failing that, the earliest viewer.
   - **Comments** the user wrote in shared workspaces stay, shown as "Removed user". **Notifications** and
     **exports** are deleted.
   - **Object storage:** the user's uploads and export archives are deleted from object storage.
   - **Audit and email:** Virelo writes the audit entry `account.purged` with counts, and sends a final
     email.

   The last active administrator cannot be purged. Make someone else an administrator first.

   A purge and a second purge of the same account (the sweep and "Delete now" at once) run one after the
   other; the second finds nothing left to do. The purge locks the user's workspaces first, so a request the
   user still has in flight (creating a workspace, uploading, starting a run) either finishes before the
   purge and is removed with the rest, or fails with a clear 409 (what it refers to was deleted) or 403 (the
   access it relied on was removed) instead of a 500 or a stray row or file. Two deletion requests sent at once schedule one deletion.

A superadmin's "Delete now" asks for the user's email address again and writes `admin.user_purge`.

### Security model

All tables are protected by Postgres row-level security, in addition to the checks in the API:

- **`comments`**: workspace members read them. Writers insert, and only as themselves. Authors edit their
  own. Authors, owners and admins delete. A trigger refuses a comment whose target (conversation, message,
  file, document or parent comment) is in a different workspace. A forged ID cannot attach a comment
  across workspaces.
  Authorship cannot be changed (another trigger), except that it is cleared when an account is purged.
- **`notifications`, `notification_prefs`, `data_exports`**: each user reaches only their own rows.
  Notifications are created only by the server, with an admin database context.
- **`data_exports`**: a user can only insert an empty, queued request (a workspace export needs the
  owner or admin role). A trigger stops users from changing anything that the server records: the
  storage key, checksum, size, expiry, statistics and ready state. A forged update cannot point an
  export at another workspace's file. Users can only set the download-link hash, attach the job, or mark
  a queued request failed.
- **`account_deletions`**: users read their own and can only set it to pending or cancelled. A pending
  request must be at least 6 days 23 hours away. Purging is server-side only.

A comment, file or document in a workspace you are not a member of returns 404, never 403.

The following actions are audited:

- `comment.moderated`: an admin deletes someone else's comment
- `data.export_requested`, `data.import_requested`, `workspace.retention`
- `account.deletion_requested`, `account.deletion_reauth_failed`, `account.deletion_cancelled`,
  `account.purged`, `admin.user_purge`
- `retention.conversations_deleted`

Archives are untrusted on import. The importer refuses:

- absolute paths, `..`, backslashes or drive letters in entry names (entries are never extracted to
  disk anyway: they are read by name, and files are stored under new, sanitised object keys)
- encrypted entries, and compression methods other than stored and deflate
- more than 200,000 entries, or more than 200 GB uncompressed
- any entry larger than the installation's upload limit
- entries over 1 MB that compress more than 200:1, and whole archives that do (beyond a 64 MB allowance)
- any JSON file over 256 MB, all JSON together over 1 GB, or more than 50,000 conversations
- manifests with another format or a newer version

Decompression never goes past an entry's declared size, and its checksum is verified.

File sizes must match the archive's index. Every record is validated before anything is written. The
import runs in one database transaction, and files copied before a failure are deleted again. Only
`tool_call`, `tool_result` and `thinking` message parts are kept. File types are sniffed again from the
content, and imported metadata cannot name storage objects (`storage_key` fields are dropped).

### Limits

| Limit | Value |
|---|---|
| Comment length | 10,000 characters |
| Mentions per comment | 20 (only current workspace members are notified) |
| Exports in progress | 1 per user per kind |
| Exports per user | 5 per day |
| Export lifetime | 7 days |
| Download link | 15 minutes, for the owner only; asking again replaces the previous link |
| Notification stream | Closes after 15 minutes, or within a minute of signing out; the browser reconnects |
| Lineage | 10 levels and 500 descendants; 50 ancestors |
| Retention | 1 to 36,500 days, or off |

### Known gaps

- Comments are not included in workspace exports, because user identities do not carry over between
  installations. They are included in personal exports.
- Imported conversations show their original messages, but their run history is a single synthetic
  "import" run.
- Re-indexing imported knowledge documents needs the embedding service. Until it runs, the documents show
  as queued.
- Imported documents are queued for indexing directly. They do not wait in the per-user job admission
  queue.
- Virelo has no passkeys yet, so deletion re-authentication is the password plus the authenticator code
  when two-factor authentication is on. Users without a password (an unfinished invitation) cannot
  delete their account themselves; a superadmin can.
- A download link cannot be handed to a download manager or another device, because it also needs the
  owner's session. This is deliberate.

## API

All endpoints are under `/api`. They need a signed-in session or an API key, except where noted. Errors use
the usual `{"detail": ...}` body.

### Comments

`target_type` is one of `conversation`, `asset` or `knowledge_document`.

| Method and path | Description |
|---|---|
| `GET /comments?target_type=&target_id=[&message_id=]` | Threads on a target, oldest first: `{threads: [{...comment, replies: [...]}], count, can_comment, can_moderate}`. With `message_id`, only threads on that message. |
| `GET /comments/counts?target_type=&target_id=` | `{total, messages: {message_id: n}}`. Per-message counts apply to conversations only. |
| `POST /comments` | Body `{target_type, target_id, message_id?, parent_id?, body}`. Returns 201 with the comment. Replies use `parent_id` (one level of nesting). Viewers get 403. |
| `PATCH /comments/{id}` | Body `{body}`. Authors only. |
| `DELETE /comments/{id}` | Returns 204. For the author, or for an owner or admin (audited as moderation). A comment with replies is replaced by "This comment was deleted". |
| `GET /workspaces/{ws}/mentionable?q=` | Up to 10 members matching `q`, as `[{id, name, email}]`. |

A comment has this shape:

```json
{"id": "…", "workspace_id": "…", "target_type": "conversation", "target_id": "…", "message_id": null,
 "parent_id": null, "author": {"id": "…", "name": "Ada", "email": "ada@example.com"},
 "body": "Can you check this, @[Bob](8c1…)?", "mentions": ["8c1…"],
 "created_at": "…", "edited_at": null, "deleted": false}
```

A mention is written in the body as `@[Display name](user-id)`. Only members of the workspace are kept as
mentions and notified. Each mentioned member gets a `mention` notification. Everyone else in the thread
gets a `comment_reply` notification.

### Notifications

| Method and path | Description |
|---|---|
| `GET /notifications?unread=&limit=&before=` | `{items, unread}`, newest first. Use `before` (an ISO timestamp) to page. |
| `GET /notifications/unread-count` | `{unread}` |
| `GET /notifications/stream` | Server-Sent Events. Sends an `unread` event with `{"unread": n}` at once and whenever the count changes (checked every 5 seconds). The stream ends after 15 minutes, or when the session is no longer valid; `EventSource` reconnects. |
| `POST /notifications/{id}/read?read=true\|false` | Marks one notification read or unread. Returns `{ok, unread}`. |
| `POST /notifications/read-all` | Returns `{ok, unread: 0}`. |
| `DELETE /notifications/{id}` | Returns 204. |
| `GET /notifications/preferences` | `{types: [{type, label, description, in_app, email}], email_digest_minutes}` |
| `PUT /notifications/preferences` | Body `{prefs: {type: {in_app, email}}}`. |

The notification types are `mention`, `comment_reply`, `workspace_invite`, `job_finished`, `export_ready`
and `account_approved`. A notification has this shape:

```
{id, type, title, body, link, workspace_id, actor, data, read, read_at, created_at}
```

`link` is always a path inside the web app.

### Exports and imports

| Method and path | Description |
|---|---|
| `POST /account/export` | Starts a personal export. Returns 202 with the export. Returns 409 if one is already running and 429 after 5 a day. |
| `GET /account/exports` | Your personal exports. |
| `GET /exports/{id}` | One export: `{id, kind, workspace_id, status, job_id, size_bytes, sha256, error, stats, created_at, finished_at, expires_at, downloadable}`. `status` is `queued`, `running`, `ready`, `failed` or `expired`. |
| `DELETE /exports/{id}` | Deletes the archive. Returns 204. |
| `POST /exports/{id}/link` | `{url, expires_at}`: a download URL valid for 15 minutes. Only a hash of its token is stored, and asking again replaces it. |
| `GET /exports/{id}/download?token=` | The ZIP. Needs both the owner's session or API key and an unexpired token from the endpoint above: 401 when signed out, 404 for anyone else (and for a workspace export once you no longer manage the workspace), 403 for a missing or expired token, 410 once the export has expired. |
| `POST /workspaces/{ws}/export` | Owners and admins. Starts the `workspace.export` job and returns 202 with the export (including `job_id`). |
| `GET /workspaces/{ws}/exports` | Your exports of this workspace. |
| `POST /workspaces/{ws}/import` | Owners and admins. Body `{asset_id, delete_archive: true}`. First upload the ZIP to the workspace as an ordinary file. Returns 202 with the job. Follow it with the jobs API. When it succeeds, `output.imported` holds the counts. |

A workspace archive is laid out like this:

```
manifest.json                 {"format": "virelo-workspace-export", "version": 1, "workspace": {...}, "counts": {...}}
README.txt
conversations/<id>.json       {id, title, created_at, updated_at, messages: [{role, content, parts, created_at}]}
conversations/<id>.md         the same conversation, readable
assets/index.json             [{id, name, mime, kind, size_bytes, sha256, source, provenance, meta, parent_id, created_at, path}]
assets/files/<id>/<name>      the files
knowledge/collections.json    [{id, name, description, documents: [{id, title, source_url, asset_id, meta}]}]
```

A personal archive (`virelo-personal-export`) has the following files. Its `conversations/`, `assets/`
and `README.txt` are laid out as in the workspace archive:

- `profile.json`
- `workspaces.json`
- `knowledge/documents.json`
- `comments.json`

If a file's object is missing from storage during an export, the file is left out of both the archive
and `assets/index.json`. Its path is listed in the export's `stats.missing_files`.

On import, IDs are remapped and parent links between files are kept.

### Retention

| Method and path | Description |
|---|---|
| `GET /workspaces/{ws}/retention` | `{conversation_days, can_edit}`. `conversation_days` is `null` when retention is off. |
| `PUT /workspaces/{ws}/retention` | Owners and admins. Body `{conversation_days: 1..36500 \| null}`. |

### Provenance

`GET /assets/{id}/lineage` returns the following fields. All of them stay inside the file's workspace.

```
{asset: {...asset, created_by_user}, ancestors: [...], descendants: [{...asset, children: [...]}],
 truncated, job: {id, kind, status, created_at, finished_at} | null,
 knowledge_documents: [{id, title, collection_id, status}]}
```

### Account deletion

| Method and path | Description |
|---|---|
| `GET /account/deletion` | `{status: none\|pending\|cancelled\|purged, requested_at, purge_after, finished_at}` |
| `POST /account/deletion` | Body `{password, code?, confirm}`, where `confirm` is your email address. Session only: API keys get 403. Returns 202. Clears the session cookie. |
| `POST /auth/login`, `POST /auth/login/mfa` | When signing in cancels a pending deletion, the response also contains `"deletion_cancelled": true`. With two-factor authentication on, that happens at `login/mfa`. |
| `GET /admin/account-deletions[?status=]` | Superadmin only. Lists deletion requests with the user's email and name. |
| `POST /admin/account-deletions/{user_id}/purge` | Superadmin only. Body `{confirm_email}`. Deletes the account now and returns 202. Works for any user except yourself and the last administrator. |
