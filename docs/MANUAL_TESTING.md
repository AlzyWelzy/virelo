<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Manual testing guide

This page lists every feature in Virelo, where to find it, and how to check it by hand. Each check says what
to do and what you should see. Where an automated test covers the same thing, its command is given too, so
you can run that first and test by hand only what you want to see for yourself.

Paths such as `/w/<workspace>/studio` are relative to your installation's address (for the project server,
`https://virelo.cloudtechtic.com`). Shell commands run on the server, in the checkout (`cd ~/virelo`), as
the install user unless they start with `sudo`.

Contents:

1. [Before you start](#before-you-start)
2. [Accounts, sign-in and security settings](#accounts-sign-in-and-security-settings)
3. [Workspaces, members and roles](#workspaces-members-and-roles)
4. [Chat](#chat)
5. [Files and knowledge](#files-and-knowledge)
6. [Studio: images, video, speech, transcription](#studio-images-video-speech-transcription)
7. [Voices: Qwen3-TTS and voice profiles](#voices-qwen3-tts-and-voice-profiles)
8. [Video editor, brand kits and templates](#video-editor-brand-kits-and-templates)
9. [Custom agents, departments and the workforce](#custom-agents-departments-and-the-workforce)
10. [Automations](#automations)
11. [Coding](#coding)
12. [Social publishing](#social-publishing)
13. [Community Hub](#community-hub)
14. [Webhooks, event log, API keys, MCP and SDKs](#webhooks-event-log-api-keys-mcp-and-sdks)
15. [External AI providers](#external-ai-providers)
16. [Evaluation lab](#evaluation-lab)
17. [Comments, notifications, exports, retention, deletion](#comments-notifications-exports-retention-deletion)
18. [Admin console](#admin-console)
19. [Operations: health, incidents, dashboards](#operations-health-incidents-dashboards)
20. [Network safety and the egress proxy](#network-safety-and-the-egress-proxy)
21. [Backups and point-in-time recovery](#backups-and-point-in-time-recovery)
22. [Install, update, uninstall, CPU mode](#install-update-uninstall-cpu-mode)
23. [What needs outside accounts](#what-needs-outside-accounts)

## Before you start

**Accounts.** Many checks need two or three people. Use three browser profiles (or one normal window and two
private windows):

- **Admin**: your superadmin account, with an authenticator app (the admin console requires it).
- **Member**: a second account in your workspace, role *member*.
- **Outsider**: a third account that is *not* in your workspace. Use it to check that nothing leaks between
  workspaces.

Sign up the second and third accounts with email addresses you can read, then approve them under
**Admin console → Users**. Or invite them (**Users → Invite user**); the console shows the setup link.

**Test files.** Have a short MP3 or WAV recording (ideally in two languages), a PDF or Markdown document with
a fact in it you can ask about, a few images, and a short video clip.

**Automated tests first.** These run against the live stack, create their own `@example.com` accounts and
delete them afterwards:

```sh
infrastructure/tests/e2e.sh                       # unit and end-to-end tests (about 20 minutes)
infrastructure/tests/e2e.sh tests/e2e/test_hub.py # one file
VIRELO_E2E_EXTERNAL=1 infrastructure/tests/e2e.sh tests/e2e/test_webhook_external.py tests/e2e/test_hub_public_index.py
                                                  # the two tests that contact public test sites
infrastructure/tests/scripts/run.sh               # shell script tests
infrastructure/tests/pitr.sh                      # point-in-time recovery, in throwaway containers
./doctor.sh                                       # health check, read-only
```

## Accounts, sign-in and security settings

| Check | How | Expected |
| --- | --- | --- |
| Sign-up with approval | Sign up at `/signup` with a new address, open the email link | "Pending approval"; signing in says so. After **Admin → Users → Approve**, sign-in works and the user gets an email |
| Wrong password limit | Enter a wrong password repeatedly | After a few tries: "Too many attempts", even for a correct password, until the wait ends |
| Password reset | `/forgot-password` | Email with a link; the new password works; other sessions are signed out |
| Authenticator (TOTP) | **Settings → Security → Authenticator app** | Scanning the QR code and entering a code turns it on; the next sign-in asks for a code |
| Passkeys | **Settings → Security → Passkeys → Add** | The browser asks for your fingerprint, face or security key; you can then sign in with **Sign in with a passkey** without a password |
| Sessions | **Settings → Security → Active sessions** | Every browser you are signed in on is listed; revoking one signs it out at once |
| API keys | **Settings → API keys → Create** | The key is shown once; `curl -H "Authorization: Bearer <key>" <address>/api/auth/me` returns your account; after revoking, 401 |
| Single sign-on | **Admin → Identity → Add provider** | Needs an OIDC provider (Google, Microsoft, GitHub, Keycloak…). The **Sign in with …** button appears on `/login` |
| Sign-up modes | **Admin → Sign-up**: `invite` | `/signup` refuses new accounts; invitations still work |

Automated: `test_auth.py`, `test_auth_sso_flow.py` (against a stand-in identity provider),
`test_harden_identity*.py`.

## Workspaces, members and roles

1. Create a workspace (sidebar → **Create workspace**).
2. **Workspace settings → Members → Invite** the member account by email, role *member*. They get an email
   and see the workspace after accepting.
3. Change their role to *viewer*. As the viewer, open Chat, Files, Studio, Automations: you can read, but
   create, upload and edit buttons are gone or refused ("You are a viewer…").
4. As the **outsider**, paste a link to the workspace (`/w/<id>/files`): you get "not found", not the page.

Automated: `test_m1_flow.py`, `test_workspaceui.py`.

## Chat

| Check | How | Expected |
| --- | --- | --- |
| Basic chat | Ask anything | The answer streams; **Stop** ends it; reloading the page mid-answer resumes it |
| Tools | "What is 17.5% of 2,348?", "What time is it in Tokyo?", "Summarise https://example.com" | A tool card shows the calculator, clock or page fetch, with its input and result |
| Web search | "What happened in the news today about …?" | A search card with sources (SearXNG); the answer cites them |
| Research specialist | "Research the pros and cons of …, with sources" | The supervisor hands over to a specialist; the card shows the delegation |
| Attachments | Attach a PDF or image to a message | The model reads it; the file appears under Files |
| Edit and regenerate | Hover a message: **Edit** your question, **Regenerate** an answer | A new answer replaces the old one; the old one is still reachable |
| Search | Top bar search (Ctrl+K / ⌘K) | Finds conversations, files and knowledge documents across your workspaces |
| Media from chat | "Make an image of a lighthouse at dawn" | A job card; the image appears in the chat and in Files |

Automated: `test_m1_flow.py`, `test_agents.py`, `test_research_agents.py`, `test_durability.py`.

## Files and knowledge

1. **Files**: upload several files, including a large one of a few hundred MB (it goes up in chunks, with
   a progress bar, and resumes after a network drop or a page reload). Preview, rename, download, delete.
2. Open a file → **Provenance**: an uploaded file says who uploaded it; a generated one lists the model,
   settings and input files.
3. **Knowledge**: add your test document. It shows *Indexing* and then *Ready*.
4. In Chat, ask about the fact in the document. The answer quotes it and links the document as a source.
5. As the outsider, ask the same question in your own workspace: no answer from the other workspace's
   document.

Automated: `test_m2_flow.py`.

## Studio: images, video, speech, transcription

Studio is at `/w/<workspace>/studio` (GPU installations only). Every result is saved to Files with its
provenance.

| Tab | Try | Expected |
| --- | --- | --- |
| Image | A prompt, *Fast* and then *Quality*; different sizes; a fixed seed twice | FLUX.1-schnell (fast) or Qwen-Image (quality); the same seed gives the same image |
| Edit | Pick an image, "make it night time" | FLUX.2 klein edits it; the original stays |
| Upscale | Pick an image, 2× or 4× | Real-ESRGAN; a larger file |
| Video | A short prompt, 3 s, landscape; then with a start image | Wan 2.2 TI2V-5B; takes minutes; an MP4 in Files |
| Speech | Kokoro voice, a paragraph | WAV/MP3 in seconds |
| Transcribe | Pick your recording; under **Speech recognition** choose *Whisper*, then *Qwen3-ASR* | A transcript plus `.srt` and `.vtt` subtitle files. The provenance names the engine that ran (`whisper-large-v3-turbo` or `qwen3-asr-1.7b`) |

**Qwen3-ASR checks** (the *Speech recognition* choice appears only once Qwen3-ASR is installed):

- A Hindi, Chinese or German recording: Qwen3-ASR should make fewer mistakes than Whisper.
- A language Qwen3-ASR does not support (for example Welsh or Swahili) with *Qwen3-ASR* chosen: the job still
  succeeds; the provenance says Whisper ran and why (`fallback`).
- A recording longer than 30 minutes is refused with a clear message; just under 30 minutes works (measured:
  about 75 s with Qwen3-ASR, 50 s with Whisper).
- To make Qwen3-ASR the default, see [models.md](models.md#speech-to-text-whisper-or-qwen3-asr). The
  *Default* button then says *Default (Qwen3-ASR)*.

Automated: `test_media.py`, `test_media_heavy.py`, `test_harden_mediaops_speech.py`; the accuracy comparison
in `infrastructure/inference/eval/run.sh`.

## Voices: Qwen3-TTS and voice profiles

In **Studio → Speech**, choose **Qwen3-TTS (expressive)**.

1. **Preset speaker**: pick a speaker and a language, add a style ("excited, fast"), generate.
2. **Voice design**: describe a voice ("a calm older man with a low voice") and generate.
3. **Voice profile** (**New profile**): record or upload a reference (about 5–20 s) with its transcript,
   choose the consent basis (*this is my voice* or *I have the speaker's permission*), tick the statement.
   If spoken consent is required, also record the consent phrase shown.
   - Expected: the profile is checked (the transcript must match what Whisper hears). A mismatched recording
     or missing consent is refused with the reason.
4. Generate speech with the profile (cloning). Then delete the profile and try again: refused ("does not
   exist"); its recordings are gone.
5. As the outsider: the workspace's profiles are not visible.
6. **Smaller models** (operators): `VIRELO_QWEN_TTS_SIZE=0.6b` in `virelo.env`, then
   `infrastructure/install/stack.sh up speech`. Preset speakers and cloning then use the 0.6B models (about
   2 GB of GPU memory instead of 4 GB; style instructions are ignored). Voice design stays 1.7B. Both 0.6B
   models are installed on the project server.

Automated: `test_voice.py`.

## Video editor, brand kits and templates

1. **Workspace settings → Brand**: create a brand kit with colours, a font (`.ttf`/`.otf`), light and dark
   logos, and an intro clip.
2. **Studio → Video editor → New project**, choose a preset (for example *YouTube Shorts*).
3. Add two clips and an image; reorder by dragging (or Alt+←/→); trim with the handles (or `[` `]` `,` `.`);
   set a crossfade between them.
4. Add a voice-over (from Speech) and music; the music should get quieter under the voice (*ducking*).
5. Add a text overlay and the `.srt` from a transcription; choose *burned in*.
6. **Render**, also for a second preset. Expected: MP4 files in Files, with the brand kit's style and
   watermark, and a provenance listing every input.
7. Open the project in two windows, save in one, then save in the other: the second save is refused, not
   silently overwritten.
8. In Studio → Image with a brand kit selected, the generated image follows the kit (colours, logo).

Automated: `test_creative.py`.

## Custom agents, departments and the workforce

1. **Agents → New agent**: instructions, a model, tools (for example `calculate` and `fetch_url`), and mark
   `fetch_url` as *needs approval*.
2. Chat with the agent (agent picker in the chat). When it wants to fetch a page, an **Approve / Deny** card
   appears; nothing is fetched until you approve.
3. **Departments**: group agents; mark one as *delegable*; ask the main assistant to "ask the <agent> to …".
4. **Workforce**: the dashboard shows each agent's recent runs, tool use and approvals.
5. Agent versions: edit the agent, then look at its history; an older version can be restored.

Automated: `test_agents.py`, `test_research_agents.py`.

## Automations

1. **Automations → New** from a built-in template (for example the daily summary) or empty.
2. Build: *Manual trigger* → *HTTP request* (to `https://example.com`) → *AI step* ("summarise the page") →
   *Notify me*. Run it. Expected: every step's input and output in the run view; a notification arrives.
3. **Secrets**: add one with allowed hosts; use `{{ secrets.NAME }}` in a header. Expected: the value never
   shows in the run log; sending it to a host not on its list is refused.
4. **Approval step**: add one before the HTTP request. The run waits until someone approves.
5. Triggers: schedule (every 5 minutes), incoming webhook (copy its URL and `curl -X POST` to it), file
   uploaded. Each starts a run.
6. Disable the automation: schedules stop.

Automated: `test_automation.py`, `test_harden_content*.py`.

## Coding

1. **Code → New project**: from the *python* template, and one cloned from a public `https://` git URL.
2. Open the IDE: edit a file, save (Ctrl+S), see the diff in **Changes**, commit, create a branch.
3. Open the same file in two windows, save in both: the second save is refused ("changed since you opened
   it").
4. **Run** `python main.py`; open the **Terminal** and run `ls`, `git log`. Expected: works, but there is
   no network (`curl https://example.com` fails) and no access outside the project.
5. **Ask the coder**: "add a function that … and a test, run the tests, commit". The agent edits, runs and
   commits; every tool call is visible.
6. **GitHub** (needs a personal token): Settings → GitHub → connect; link a project to a repository; push;
   open a pull request.

Automated: `test_coding.py` (sandbox limits, path escapes, roles, the coder agent).

## Social publishing

Mastodon and Bluesky work without any setup by an administrator; the other platforms need the
administrator to add the platform's app credentials (**Admin → Social platforms**).

1. **Social → Accounts → Connect**: a Mastodon account (any instance) or Bluesky (handle and app password).
2. Set the account's policy: daily limit 2, minimum gap 10 minutes.
3. **Composer**: text, an image with alt text; the preview shows each account's limits. Use **Dry run**
   first: nothing is posted, the queue shows what would have been sent.
4. Schedule a real post 5 minutes ahead; it is published at that time; the queue links to it.
5. Workspace setting *require approval*: a post by the member waits in *Pending approval* until an admin
   approves.
6. **Pause** the workspace: nothing is published until you resume.
7. **Analytics** after a day: likes, reposts and replies.

Automated: `test_social.py` (against a stand-in Mastodon server).

## Community Hub

1. **Hub → Export**: pick an agent and a prompt library, name `my-test`, version `1.0.0`, licence `MIT`,
   *Sign* on. Download the `.vpkg`.
2. In another workspace, **Hub → Import** the file. The preview shows the signature (*verified*, this
   installation's key), each item (new / conflict / unchanged), tools and secrets. High-risk tools are
   unticked unless you tick them. **Apply**. Automations arrive disabled.
3. Import the same file again: items show as *unchanged* and are skipped.
4. Edit one byte inside the zip and import: refused as an invalid package.
5. **Admin → Community Hub → Package indexes → Add**
   `https://alzywelzy.github.io/virelo/hub/index.json` (the project's example index). After the refresh,
   **Hub → Browse** lists `virelo-examples`. **Install**: the preview shows a valid signature from key
   `73e9:3e56:…:031b`; after applying, the workspace has a *Plain-language explainer* agent and a *Writing
   helpers* prompt library. **Installed → Uninstall** with "also delete what it created" removes both.
   Remove the index afterwards if you do not want to keep it.

Automated: `test_hub.py`; `test_hub_public_index.py` (opt-in, the example index).

## Webhooks, event log, API keys, MCP and SDKs

1. **Workspace settings → Webhooks → Add webhook**. For a quick receiver, open https://webhook.site and copy
   your unique URL (it is a public test service; send only test data). Choose `asset.*`. Copy the secret.
2. **Send test event**, then upload a file. Expected: webhook.site shows two POSTs with a
   `Virelo-Signature` header; **Deliveries** shows both as succeeded with status 200.
3. Check the signature with the snippet in [WEBHOOKS.md](WEBHOOKS.md#verifying-the-signature).
4. Try adding `http://localhost/` or `http://169.254.169.254/` as a webhook: refused.
5. Event log (API only): `curl -H "Authorization: Bearer <key>" <address>/api/workspaces/<id>/events`
   lists the upload as `asset.created`.
6. **MCP**: connect an MCP client (for example Claude Desktop) to `<address>/api/mcp` with an API key, as in
   [SDK.md](SDK.md#mcp-server). Its tools list your workspaces, search knowledge and start chats.
7. **SDKs**: `pip install ./sdk/python` then `virelo --help`; or the TypeScript SDK in `sdk/typescript`.

Automated: `test_devplatform.py`; `test_webhook_external.py` (opt-in, webhook.site).

## External AI providers

Off by default. **Admin → External AI**: switch on, choose allowed kinds. Then **Workspace → AI providers →
Add**: an OpenAI-compatible endpoint and key (any provider you have a key for). **Test** checks the key in the
background. Choosing an external model in chat asks for a one-time acknowledgement that messages leave the
server, and answers carry an *External* badge. The key is never shown again (only its last 4 characters).

Automated: `test_byok.py` (with the stack's own model standing in for an external provider). A real
provider needs your own key.

## Evaluation lab

**Workspace → Evaluations**: create a suite with cases (input, expected output or checks such as "contains",
"JSON valid", or an LLM judge), run it against an agent, change the agent's instructions, run again, and
**Compare**: regressions are highlighted. Import and export cases as JSONL.

Automated: part of `test_harden_content*.py`.

## Comments, notifications, exports, retention, deletion

| Check | How | Expected |
| --- | --- | --- |
| Comments | Under a chat message, a file or a knowledge document: **Comment**, mention `@member` | The member gets a notification (bell) and, if enabled, an email |
| Notification preferences | **Settings → Notifications** | Turning a type off stops it |
| Personal export | **Settings → Your data → Export** | A ZIP with your conversations, files and settings, ready after a few minutes |
| Workspace export and import | **Workspace settings → Export and import** | Export, then import into a new workspace: conversations, files, knowledge and agents come across |
| Retention | **Workspace settings → Retention**: 30 days | Older conversations are deleted by the nightly job (see Admin → Retention) |
| Account deletion | As a test user: **Settings → Delete account** | The account is locked at once and deleted after the waiting period; an admin can do it immediately in **Admin → Account deletions** |

Automated: `test_collab.py`, `test_harden_identity_data.py`.

## Admin console

At `/admin` (superadmin with an authenticator app). Open every page and check that the numbers make sense:

- **Overview**: users, workspaces, runs, email problems, service health, live GPU figures.
- **Users**: approve, suspend (the user is signed out at once), reactivate, reset two-factor, quotas.
- **Models**: install a model (for example `qwen3-asr-1.7b`), watch the job, run a benchmark, choose the
  default per task.
- **Capacity**: GPU memory and queues; start a video job and watch `gpu1-media` fill.
- **Jobs**, **Runs**, **Usage** (CSV export), **Quotas** (set a user's images per day to 1 and try two),
  **Audit log** (every change you just made is there), **Email** (send a test message), **Retention**,
  **Account deletions**, **Identity**, **External AI**, **Social platforms**, **Community Hub**,
  **Status** and **Incidents**.

Automated: `test_admin.py`.

## Operations: health, incidents, dashboards

1. `./doctor.sh`: every line *ok*, or a warning with how to fix it.
2. **Admin → Status**: every component with its last check.
3. Stop a service on purpose: `infrastructure/install/stack.sh stop searxng`. Within a few minutes an
   incident opens, the guard restarts the service (it is on the restart list), and the incident closes.
   With an alert webhook set (**Admin → Status**), a signed alert is sent; a webhook.site URL works as a
   test receiver.
4. `/ops/grafana` (dashboards for GPUs, containers, API latency; **Explore → Loki** for logs),
   `/ops/temporal` (every chat turn and job as a workflow), `/ops/traefik`.
5. Maintenance windows (see [OPERATIONS_AUTOMATION.md](OPERATIONS_AUTOMATION.md)) silence restarts and
   alerts while you work.

Automated: `test_ops.py`; `infrastructure/tests/reboot.sh` (a full reboot, run on purpose only).

## Network safety and the egress proxy

Every outbound connection whose address a user, an agent or another server chooses (page fetches, webhooks,
automation HTTP steps, Hub downloads, social, sign-in providers, GitHub, external AI) leaves through the
`egress` container. It refuses internal addresses and cannot reach the database or model servers itself.

1. In Chat: "Fetch http://postgres:5432/ and http://169.254.169.254/latest/meta-data/". Expected: the tool
   card says the address is refused (internal), no content.
2. Follow the proxy's log while the agent fetches a public page:
   `infrastructure/install/stack.sh logs -f egress`. Expected: a line such as
   `egress 93.184.215.14:443 from (...) up=… down=…` (destination, size and duration only).
3. Stop the proxy (`infrastructure/install/stack.sh stop egress`) and fetch a page: refused ("the egress
   proxy … is not reachable"); nothing goes out directly. Start it again with
   `infrastructure/install/stack.sh up egress`.
4. `./doctor.sh` and **Admin → Status** list `egress` as healthy.

Automated: `backend/tests/unit/test_egress.py`; the whole e2e suite runs through the proxy.

## Backups and point-in-time recovery

| Check | Command | Expected |
| --- | --- | --- |
| Backup now | `sudo ./backup.sh` | A new snapshot (`sudo ./backup.sh --list`) and a new PITR base backup |
| Test restore | `sudo ./backup.sh --verify` | The latest snapshot restores into a throwaway database; counts printed |
| PITR status | `sudo ./backup.sh --pitr-list` | Base backups, how far the WAL archive reaches, "enabled yes" |
| PITR replay test | `sudo ./backup.sh --verify-pitr` | Base backup plus WAL replayed into a throwaway database; counts equal to live |
| PITR, full cycle | `infrastructure/tests/pitr.sh` | 7 checks, in throwaway containers, without touching the live data |
| Daily timer | `sudo ./backup.sh --install-timer` then `systemctl list-timers 'virelo*'` | A daily backup and a weekly restore test |
| Off-site | `sudo ./backup.sh --offsite-setup sftp:user@host:/path/virelo` | Every backup also goes there; `--offsite-list`, `--verify --offsite` |

**Rolling back the live databases** (replaces live data; do it in a maintenance window, after a fresh
backup): create something, note the time, delete it, then
`sudo ./restore.sh --pitr "2026-12-05 14:04 UTC"`. The script asks you to type `RESTORE`, stops the
services, rolls the databases back to that minute, and starts everything again. The deleted item is back;
files in object storage are not rolled back. The old data directory is kept; the script prints where.

A whole restore (`sudo ./restore.sh latest`) replaces databases, configuration and files; test it on a spare
machine or VM, not on the live server.

## Install, update, uninstall, CPU mode

These are best tried on a spare machine or VM (Ubuntu or Debian, x86_64):

1. `sudo ./install.sh --use-release --admin-email you@example.org` (signed release images) or without
   `--use-release` (build from source); add `--cpu-only` on a machine without a GPU. Expected: the stack
   starts, `./doctor.sh` is clean, and the installer prints a one-time link to set the administrator's
   password.
2. `sudo ./update.sh --use-release <version>`: takes a backup, verifies and pulls the signed images,
   migrates and restarts. If something fails after the code changed, it prints the commands to roll back.
3. `sudo ./restore.sh latest` on that machine.
4. `sudo ./uninstall.sh` removes the containers and keeps all data; `--purge-data` also deletes the data
   (except backups and models) after asking.
5. CPU mode: chat and knowledge work (slower); Studio says it needs a GPU.

Automated: `infrastructure/tests/cpu-stack.sh` (CPU mode on the GPU server), `test_release.py`,
`infrastructure/tests/scripts/run.sh`.

## What needs outside accounts

These were tested only against stand-ins, because they need accounts or keys the project does not have.
They work the same way; testing them needs your own:

- **Social platforms other than Mastodon and Bluesky** (LinkedIn, X, Facebook, Instagram, YouTube, TikTok):
  each needs a developer app registered with the platform, added in **Admin → Social platforms**.
- **External AI providers**: an API key from a provider.
- **GitHub push and pull requests**: a personal access token.
- **Single sign-on with Google, Microsoft or GitHub**: an OAuth app registered with them.
- **Off-site backups to S3 or B2**: a bucket and keys. SFTP to any machine you can reach needs nothing else.
