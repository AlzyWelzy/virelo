# Social media: accounts, scheduling, approvals and analytics

Virelo can publish posts to social networks from a workspace. You write a post once, adapt it per account,
attach images or videos from the workspace's files (including videos rendered in the video editor), and
publish it now or at a set time. Virelo talks to each network through that network's official API, using
tokens for the accounts people connected. Nothing goes through a third-party scheduling service, and Virelo
sends no telemetry.

Every platform is **off** until an administrator enables it in the admin console.

This page is for operators (first part) and API users (second part).

## What it does

- **Accounts** (Social → Accounts, `/w/<workspace>/social?tab=accounts`): workspace owners and admins connect
  accounts and set a policy for each one. The policy has a daily limit (a rolling 24 hours), a minimum gap
  between two posts, whether automations may publish without approval, and visibility or privacy where the
  platform has it. Removing an account revokes its token at the platform when the platform supports that.
- **Composer**: one text with hashtags, an optional link, and up to 10 images or videos from Files with alt
  text. You can write custom text for each account. A live preview checks every account's limits (characters,
  media count, formats and sizes). **Prepare for a platform** converts a file into a new workspace file with
  the right format, size and aspect ratio. **Assist** drafts or rewrites the text with the workspace's AI
  model and brand voice.
- **Calendar**: month and week views. Drag a scheduled post to another day to move it (it keeps its time).
  Keyboard users can use **Move** instead.
- **Queue**: filter posts by status and see each account's outcome, link and engagement. From the queue you
  can approve or reject, edit, retry failed accounts, unschedule, duplicate, refresh engagement, download a
  package (a ZIP with the final text for each account and a list of the media, for posting by hand) or delete a post.
- **Analytics**: likes, reposts, replies and views (where the platform reports them), by account and top
  posts, over 7, 30 or 90 days. Counts are read from the platforms once a day at 04:15 UTC, or on request
  from the queue. Dry runs are not counted.
- **Approvals**: a workspace can require approval. Posts that members (not owners or admins) schedule then
  wait in *Pending approval*. Posts created with an API key (automations, agents, scripts) always need
  approval unless the account's policy allows autonomous publishing. The same applies when an API key
  schedules or edits a post a person wrote. An API key cannot turn on autonomous publishing, turn off
  approvals or resume a paused workspace. Editing a scheduled post checks it again, and an edit that needs
  approval sends it back to *Pending approval*. Approvals are made by people in the web app, never with an
  API key. Approvers get a `social_approval` notification, and the author gets a
  `social_review` notification with the decision.
- **Pause (kill switch)**: owners and admins can pause all publishing in a workspace. Nothing is sent while
  the workspace is paused. When you resume, posts whose time passed are either published now or returned to
  drafts.
- **Dry run**: a post or workspace default that runs every check and the media conversion but sends nothing.
  This is useful for testing an automation.

### Post lifecycle

```
draft ──schedule──► scheduled ──(time comes)──► publishing ──► published
  ▲   └─(approval needed)─► pending_approval ──approve──► scheduled          └──► failed
  └──────────── reject / unschedule ◄───────────────┘
```

A post with several accounts is *published* when every account succeeded and *failed* when at least one
failed. Each account's outcome (link, error, attempts) is shown separately, and **Retry** sends only to the
accounts that failed.

## Platforms

| Platform | Connect with | Text limit | Media | Admin setup |
| --- | --- | --- | --- | --- |
| Mastodon (and compatible servers) | the person's server address (OAuth with PKCE) or an access token | the server's own limit (500 by default) | 4 images or 1 video | enable only |
| Bluesky | handle and an **app password** (optionally a PDS address) | 300 | 4 images | enable only |
| LinkedIn | OAuth | 3,000 | 9 images | developer app |
| X | OAuth 2.0 with PKCE | 280 | 4 images | developer app |
| Facebook Page | OAuth (Meta app) | 63,206 | 10 images or 1 video | developer app |
| Instagram (professional account) | OAuth (same Meta app) | 2,200 | 10 images or 1 video | Meta app, and a public Virelo address |
| YouTube | OAuth (Google) | 5,000 (description) | 1 video | developer app |
| TikTok | OAuth (Login Kit) | 2,200 | 1 video | developer app |

Text is counted the way each platform counts it: Mastodon and Bluesky count characters as people see them
(grapheme clusters; on Mastodon every link counts 23); Bluesky also allows at most 3,000 bytes; X uses its
weighted count (most Latin text 1, other scripts 2, an emoji or emoji sequence 2, a link 23) of the
NFC-normalised text; TikTok counts UTF-16 code units, as its API documents, so an emoji such as 😀 counts 2
and an accent typed as a separate combining mark counts on its own. Instagram, Facebook, LinkedIn and YouTube
do not document their unit; Virelo counts UTF-16 code units for them too (never less than what they count), and
YouTube descriptions are also limited to 5,000 bytes. Video titles taken from the first line are shortened
between whole characters, never inside an emoji or between a letter and its accent.

### Setting up a platform (admin console → Social platforms)

1. For **Mastodon** and **Bluesky**, open **Configure**, tick **Enabled** and save. People connect with their
   own server or app password. No developer app is needed.
2. For the others, create an app in the platform's developer console (the dialog names it), then add this
   redirect URL:

   ```
   https://<your Virelo address>/api/social/oauth/callback
   ```

   Copy it from the dialog. It is built from `VIRELO_PUBLIC_URL`. Then paste the client ID and secret, tick
   **Enabled** and save. The secret is stored encrypted and never shown again. Leave the secret field empty
   to keep the stored one.
   - **LinkedIn**: products *Share on LinkedIn* and *Sign In with LinkedIn using OpenID Connect*. The API
     version defaults to `202610`. LinkedIn retires versions after about a year, so set a newer one in the
     dialog when needed.
   - **X**: OAuth 2.0 with the *Read and write* permission and type *Web App*. Posting limits depend on your
     X API access level. Accounts default to 15 posts a day, so set each account's limit to match.
   - **Facebook / Instagram** share one Meta app. Configure it under **Facebook Page**, then enable
     **Instagram** as well. The Graph API version defaults to `v23.0`. Instagram fetches media from a URL,
     so Virelo serves each file under a signed link that expires after 3 hours
     (`/api/social/media/<token>/<name>`). Your Virelo address must be reachable from the internet for this
     to work.
   - **YouTube**: enable *YouTube Data API v3* in Google Cloud and create an OAuth client of type *Web
     application*. Uploads from projects Google has not audited stay **private**.
   - **TikTok**: Login Kit and Content Posting API. Until TikTok audits the app, posts are visible only to the
     account owner (`SELF_ONLY`).
3. Switching a platform off stops publishing to its connected accounts as well. Their posts fail with a
   clear message, and the accounts stay connected.

### Local servers

Virelo connects only to public addresses. Every request to a platform, a link preview or an image goes
through a transport that resolves the name and refuses private, loopback, link-local and other reserved
addresses, including after redirects. To let people connect a Mastodon-compatible server or a Bluesky PDS on
your own network, list its exact host name (optionally with `:port`) under **Local servers**. Plain `http` is
allowed only for hosts on that list.

### Reliability

- **One workflow per post** in Temporal. It waits for the scheduled time and wakes up when the post is edited,
  moved, approved or unscheduled. It survives worker restarts.
- **Retries**: temporary errors (network errors, 5xx, rate limits) are retried after 30 s, 2 min, 10 min and
  30 min, which makes 5 attempts in total. When the platform sends `Retry-After`, Virelo waits that long
  instead. Permanent errors (rejected content, missing permissions) fail at once. An expired or revoked token
  marks the account *Needs reconnecting* and notifies its managers (`social_failed`).
- **No duplicates**:
  - Mastodon gets an `Idempotency-Key` header that stays the same for every attempt of a post.
  - Bluesky records get a deterministic record key, and Virelo checks for the record before writing it again.
  - Other platforms have no idempotency key. If a request's outcome is unknown (for example, the connection
    dropped after sending), Virelo marks that account as failed and does not retry automatically, so the
    post is never doubled. Check the account, then use **Retry** if needed.
- **One sender per account at a time**: before sending, an attempt claims the account's post (its status
  becomes *publishing*, with a claim time) while holding a lock on the account. A second attempt that finds a
  live claim (a duplicate timer, a restarted scheduler) waits for it instead of sending the same post again.
  Publishing heartbeats during long uploads, so a slow upload is never mistaken for a dead worker.
- **Interrupted attempts**: when the worker sending a post died, the next attempt knows the post may have
  reached the platform. On Mastodon and Bluesky it sends again within the platform's de-duplication window
  (under an hour); after that, and on every other platform, the account is marked failed with "Publishing was
  interrupted …; it may or may not have been published. Check the account before retrying." Nothing is sent
  again blindly. A post left *publishing* by a scheduler that no longer runs (terminated, lost with Temporal's
  history) is settled within about 15 minutes of turning an hour old by the `virelo-social-recover` schedule:
  accounts never tried are marked failed with "nothing was sent", accounts that were being sent get the
  message above, and the post becomes *failed*, so **Retry** works. Posts whose scheduler still runs (for
  example, waiting for a rate limit) are left alone.
- **Limits** are checked when a post is scheduled and again just before sending. A post over an account's
  daily limit or minimum gap waits in the queue with a note. Posts being sent to the same account at that
  moment count as sent, so several posts due at once cannot together exceed the limit or the gap.
  A post waiting like this (or held by the kill switch) can still be unscheduled, back to a draft, as long as
  nothing has been sent to any of its accounts yet.
- **Tokens** are refreshed in advance by a schedule that runs every 30 minutes
  (`virelo-social-token-refresh`), and again just before publishing if they expire within 5 minutes.
  Refresh is serialised per account, so rotating refresh tokens are never used twice.

### Background jobs

| Kind | Queue | What it does |
| --- | --- | --- |
| `social.media.prepare` | `cpu-media` | converts an image (Pillow: orientation, metadata and GPS stripped, crop, resize, re-encode) or a video (FFmpeg, H.264/AAC MP4) for a platform, as a new file. Videos (up to 2 GB) are streamed to a scratch file and converted on disk, never held in memory; FFmpeg may only read that local file as one of a fixed list of audio/video/image formats (no network protocols, playlists or concat scripts) and runs with CPU-time, file-size and memory limits |
| `social.assist` | `cpu-default` | drafts or rewrites post text with the workspace's chat model |
| `social.metrics` | `cpu-default` | refreshes engagement counts for one post on request |

Publishing itself runs as Temporal activities on the worker's normal task queue. The `virelo-social-metrics`
schedule collects engagement for posts published in the last 30 days.

### Security and privacy

- Account tokens, app passwords and client secrets are encrypted with the instance key, each bound to its
  own row. They are never returned by the API, written to logs or included in audit entries. The database
  table that holds them has no access for workspace members at all; only the system can read it.
- Workspace isolation is enforced by Postgres row-level security on every social table. Posts can only
  reference accounts of the same workspace (composite foreign keys). People outside the workspace get `404`.
  Viewers can only read. Members can compose and schedule. Owners and admins manage accounts, settings,
  approvals and the kill switch.
- The OAuth `state` is signed and bound to the browser that started the flow by a short-lived cookie, and
  each code is used once. A callback opened in another session, or replayed, is refused.
- Every change is in the audit log (`social.account_connect`, `social.post_schedule`, `social.publish`,
  `social.publish_failed`, `social.pause`, and others). `social.post.published` and `social.post.failed`
  events are emitted for automations.
- Image metadata, including GPS, is removed whenever an image is converted.

### Limits of this release

- Only Mastodon has been tested end to end, against a fake Mastodon-compatible server in the e2e suite. The
  other adapters (Bluesky, LinkedIn, X, Facebook, Instagram, YouTube, TikTok) are tested only against
  recorded-shape mock responses (`httpx.MockTransport`). No real platform was contacted during development.
  Expect small fixes the first time each one is used with a real app.
- Bluesky, LinkedIn and X take images only here (no video). YouTube and TikTok take one video and no images.
- Threads (a series of posts), first comments, stories, reels-specific options and polls are not supported.
- Engagement counts depend on what each platform exposes to the app. Views are reported only where available.

### Testing

- Unit tests: `cd backend && uv run pytest tests/unit -q -k social`.
- Row-level security:

  ```
  ./infrastructure/install/stack.sh exec -T postgres \
    psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_social.sql
  ```

  It prints `PASS: social row-level security`.
- End to end: `infrastructure/tests/e2e.sh tests/e2e/test_social.py`. The test starts a small fake Mastodon
  server inside the test container and adds the container's address to the local servers list itself, so
  the worker must be able to reach the test container on the backend network. That is the default for
  `e2e.sh`.

---

# API

All endpoints are under `/api` and accept a session or an API key. `{ws}` is a workspace ID. A resource in
another workspace answers `404`. Members get `403` for actions reserved to owners and admins.

## Platforms and accounts

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/social/platforms` | enabled platforms, their limits and how to connect |
| GET | `/workspaces/{ws}/social/accounts` | connected accounts, without tokens |
| POST | `/workspaces/{ws}/social/accounts/connect` | `{platform, instance_url?, handle?, app_password?, access_token?}`. Bluesky and Mastodon tokens connect directly; OAuth platforms return `{redirect_url}` to open in the browser |
| GET | `/social/oauth/callback` | OAuth redirect target; returns to `/w/{ws}/social?tab=accounts` with `connected=<number of accounts>` or `connect_error=<code>` (`expired`, `signed_out`, `cancelled`, `unavailable`, `no_accounts`, `forbidden`, `failed`) |
| PATCH | `/social/accounts/{id}` | policy: `{max_per_day?, min_gap_minutes?, autonomous?, visibility?, privacy?}` |
| DELETE | `/social/accounts/{id}` | removes the account and revokes the token; its scheduled posts return to drafts |

## Workspace settings and kill switch

| Method | Path | Notes |
| --- | --- | --- |
| GET, PATCH | `/workspaces/{ws}/social/settings` | `{require_approval, default_dry_run, brand_voice}`; GET adds `paused`, `paused_at`, `paused_by` and post counts by status |
| POST | `/workspaces/{ws}/social/pause` | stop all publishing |
| POST | `/workspaces/{ws}/social/resume` | `{publish_overdue: bool}` |

## Posts

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/workspaces/{ws}/social/posts` | `?status=` (repeatable), `start`, `end` (calendar range), `limit` (max 500) |
| POST | `/workspaces/{ws}/social/posts` | create a draft: `{body, hashtags?, link_url?, media?: [{asset_id, alt}], targets?: [{account_id, text?}], scheduled_at?, dry_run?}` |
| POST | `/workspaces/{ws}/social/preview` | the same fields; returns, per account, the final text, its length against the limit and any problems, without saving |
| GET, PATCH, DELETE | `/social/posts/{id}` | only drafts, pending and scheduled posts can be changed |
| POST | `/social/posts/{id}/schedule` | `{scheduled_at?: null = now, dry_run?}`, which may move the post to `pending_approval` |
| POST | `/social/posts/{id}/reschedule` | `{scheduled_at}` |
| POST | `/social/posts/{id}/unschedule` | back to draft |
| POST | `/social/posts/{id}/approve`, `/reject` | `{comment?, version?}`, people only (not API keys); with `version` (from the post), `409` if the post changed since it was read |
| POST | `/social/posts/{id}/duplicate` | new draft |
| POST | `/social/posts/{id}/retry` | failed accounts only |
| POST | `/social/posts/{id}/metrics` | refresh engagement now (`202`, a job) |
| GET | `/social/posts/{id}/package` | ZIP with the final text per account and a media manifest |

## Helpers

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/workspaces/{ws}/social/assist` | `{brief?, text?, platforms?, tone?, link_url?, language?}`; returns a job (`202`); poll `/api/jobs/{id}` |
| POST | `/workspaces/{ws}/social/link-preview` | `{url}` → title, description, image (fetched through the safe transport) |
| POST | `/workspaces/{ws}/social/media/prepare` | `{asset_id, platform, aspect?: "1:1" \| "4:5" \| "9:16" \| "16:9" \| "1.91:1"}`; returns a job (`202`) |
| GET | `/social/media/{token}/{name}` | signed, expiring media link for platforms that fetch media by URL |
| GET | `/workspaces/{ws}/social/analytics` | `?days=7..90`: totals by account and top posts |
| GET | `/workspaces/{ws}/social/people` | member display names (for “submitted by” and “approved by”) |

## Admin

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/admin/social/platforms` | every platform, its status, redirect URL and the local servers list (no secrets) |
| PUT | `/admin/social/platforms/{key}` | `{enabled, client_id?, client_secret?, api_version?}` |
| PUT | `/admin/social/network` | `{private_hosts: ["social.lan", "10.0.0.12:8080"]}` |
