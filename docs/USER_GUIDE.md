# User guide

This page is for people who use Virelo every day: chatting, finding things, managing a workspace. Its last
sections are for operators and integrators (what was added, the API and the database rules).

Everything runs on your own server. No message, file or search ever goes to an outside AI service, and
nothing is measured or reported anywhere.

## Workspaces

A **workspace** holds conversations, files, knowledge, agents and automations, and the people who can see
them. Each person has one of four roles:

| Role | Can |
|------|-----|
| Owner | Everything, including deleting the workspace and making other owners |
| Admin | Manage members, invitations and settings |
| Member | Chat, upload, build agents and automations |
| Viewer | Read everything; change nothing |

Switch workspaces with the menu at the top of the sidebar. **Create workspace** is in the same menu.

## Home

**Home** (first link under the workspace menu, or `/home`) is the workspace dashboard:

- **Quick actions**: new chat, upload files, add knowledge, invite people (owners and admins), search.
- **Get started**: a checklist for new users (create a workspace, upload a document, ask a question with web
  search). It ticks itself off as you do these things and disappears when all three are done. The × hides it
  in this browser.
- **A quick tour** while the workspace is still empty: what Chat, Files, Knowledge, Agents, Automations and
  Studio are for.
- **Recent conversations** and **recent files**.
- **Jobs**: long-running work (indexing, images, video, speech) with live progress, and the last few that
  finished or failed.
- **Knowledge**: collections, documents (ready, being indexed, failed) and indexed passages. Deleting a file
  also deletes the knowledge document made from it, so its passages leave search at once (also while it is
  still being indexed).
- **Your usage**: what you used against this installation's local limits (answers at once, model tokens and
  daily media allowances in the last 24 hours, storage, workspaces you own). These limits only share one
  server fairly between its users; nothing is bought or billed. Your administrator sets them.
- **Invitations** addressed to you, with **Accept** and **Decline**.

## Chat

Type in the message box and press **Enter** (**Shift+Enter** for a new line). Virelo decides by itself when
to use a tool:

- **Web search**, **Browse** and **Read web page** look things up on the internet through the server's own
  search engine and sandboxed browser.
- **Knowledge search** searches the workspace's documents.
- **Read attachment** reads files you attached to your message.
- **Delegated** hands a larger sub-task to a specialist (researcher, analyst, writer, ...) or a custom agent.

Each tool call appears as a card. Click it to see what was asked and what came back. Cards for searches and
pages show their **sources** as chips. Under the answer, **Sources** collects every page that was read, every
knowledge document that was quoted and the search results: web sources open in a new tab, a knowledge
source opens the document in Knowledge. The model also cites knowledge passages as `[1]`, `[2]` in its text.

### Attaching files

Click the paper clip, drag files onto the message box, or paste them. Up to 10 files per message. They are
uploaded to the workspace's Files first (you see the progress), then sent with the message. Virelo reads
PDF, Word, PowerPoint, Excel, CSV, Markdown, HTML, JSON and plain text files up to 25 MB; for larger files it
suggests adding them to Knowledge instead. Images, audio and video can be attached but have no text to read.
Attached files show above your message; click one to open it in Files.

### Stop, regenerate, edit

- **Stop** (the square button, or **Esc** in the message box) cancels the answer.
- **Regenerate** under the last answer asks again; the old answer is replaced. After a failed or stopped
  answer the button is **Try again**.
- **Edit** under your last message (or **↑** in an empty message box) puts it back in the message box. Change
  the text or the attached files and send: the answer below it is replaced. You can only edit your own
  messages.
- **Copy** copies an answer; code blocks have their own **Copy code** button.

If your connection drops while an answer is streaming, the page reconnects and continues where it left off;
if live updates are unavailable it falls back to checking progress every few seconds.

### Conversations

Rename or delete a conversation from its **⋯** menu in the sidebar (or double-click its title). With more
than eight conversations, a filter box above the list narrows them by title. To search inside messages, use
search (below).

## Search

Press **Ctrl+K** (**⌘K** on a Mac) anywhere, or click the magnifier next to **New chat**. Without a query it
offers quick actions and your recent conversations. Type to search the current workspace's conversation
titles and message text, file names, knowledge documents and collections, agents, automations and code
projects. Use **↑** and **↓** to move, **Enter** to open, **Esc** to close. Search only ever covers
workspaces you are a member of.

## Keyboard shortcuts

| Keys | Does |
|------|------|
| Ctrl/⌘ + K | Search and jump to a page |
| Ctrl/⌘ + Shift + O | New chat |
| / | Focus the message box |
| Enter / Shift + Enter | Send / new line |
| Esc | Stop the answer (in the message box), close a dialog, cancel an edit |
| ↑ | Edit your last message (in an empty message box) |
| ? | Show the shortcuts |

Single-key shortcuts never fire while you are typing in a field. **Keyboard shortcuts** is also in the
account menu at the bottom of the sidebar.

## Workspace settings

Open **Workspace settings & members** from the workspace menu.

- **General**: rename the workspace (owners and admins).
- **Members**: add someone who already has an account by email, change roles, remove people. With many
  members a filter box appears.
- **Invitations** (owners and admins): invite an email address, even before that person has an account.
  Only an owner can invite another owner. The invitation stays open for 14 days; you can revoke it. If the
  address has no account, an email explains how to sign up (only when your server has email configured);
  people who already have an account get a notification. They accept the invitation on their home page. If
  adding a member fails because there is no account yet, **Invite by email instead** fills in the
  invitation form.
- **Leave workspace**: anyone can leave; the last owner has to make someone else an owner first.
- **Delete workspace** (owners): type the workspace's name to confirm. This deletes all of its
  conversations, files and knowledge for everyone.

## Accessibility

- Every page has a **Skip to content** link (press Tab once) and a main landmark.
- All controls are reachable with the keyboard and show a visible focus ring.
- Light and dark themes follow your system setting; motion is reduced when your system asks for it.
- Dialogs trap focus and close with Esc; the search list is an ARIA combobox.
- Pages work from 390 px wide phones to wide desktop screens; on small screens the sidebar opens from the
  menu button.

---

## For operators

### What this adds

- Migration `workspaceui_01` (after `hub_01`): table `workspace_invitations` and the function
  `app_user_email()`; a new permissive insert policy on `workspace_members` (`wm_insert_invited`).
- A low-risk agent tool `read_attachment` (in the supervisor and the custom-agent tool registry). Custom
  agents only get it when it is ticked in their tool list. **Restart the API and the worker** after upgrading,
  so the worker registers the new tool activity.
- No new services, containers, dependencies or settings. No telemetry.

### Security model

- Every query runs with the caller's row-level security. Home, search, retry and invitation endpoints of a
  workspace you are not a member of answer **404**.
- `read_attachment` runs as the user who started the answer, refuses files outside the run's workspace,
  caps size at 25 MB, uses the bounded knowledge parsers (no macros, no scripts) and labels the text as
  untrusted.
- Invitations: managers see and manage their workspace's invitations; the invitee sees only invitations
  addressed to their own email (case-insensitive) and may only accept or decline them. Joining is allowed by
  the database only with exactly the invited role, while the invitation is pending and unexpired, and only
  for the caller's own user id. The table grants `UPDATE` on `status` and `responded_at` only, so nobody can
  rewrite an invitation's address, role or workspace. Database test: `tests/sql/rls_workspaceui.sql`.
- Audit events: `workspace.invite`, `workspace.invite_revoke`, `workspace.invite_accept`,
  `workspace.invite_decline`.
- At most 50 open invitations per workspace. Invitation emails go only to addresses without an account and
  only through your configured email provider.

### API

All under `/api`, signed-in session or API key; state-changing calls need the usual Origin check.

| Method and path | Purpose |
|-----------------|---------|
| `GET /workspaces/{ws}/home` | Dashboard: recent conversations and files, active and recent jobs, counts, knowledge stats |
| `GET /me/usage` | `{items: [{key, used, limit, unit}]}`: the caller's usage against effective local quotas |
| `GET /me/onboarding` | `{workspace, upload, ask, web_search}` booleans, derived from what the user did |
| `GET /workspaces/{ws}/search?q=&types=&limit=` | Substring search (case-insensitive, wildcards literal) over `conversations` (titles and message text, with a snippet), `files`, `documents`, `collections`, `agents`, `automations`, `projects`; `types` is a comma list, default all; `limit` 1 to 25 per type |
| `POST /conversations/{id}/messages` | Now also takes `attachments: [asset id, ...]` (max 10, same workspace, else 422); the user message gets `{"type": "attachment", ...}` parts |
| `POST /conversations/{id}/retry` | `{}` regenerates the last answer; `{content, attachments?}` edits the last user message first (own messages only). 409 while an answer runs; 403 for viewers |
| `GET /workspaces/{ws}/invitations` | Invitations of a workspace (owners and admins) |
| `POST /workspaces/{ws}/invitations` | `{email, role}`; 409 if already a member or already invited |
| `DELETE /invitations/{id}` | Revoke (owners and admins) |
| `GET /me/invitations` | Open invitations addressed to the caller |
| `POST /invitations/{id}/accept` | Become a member with the invited role; returns the workspace |
| `POST /invitations/{id}/decline` | Decline |

Messages now include `created_by` (the author of a user message).

### Tests

- Unit: `backend/tests/unit/test_workspaceui_attachments.py`, `backend/tests/unit/test_workspaceui_api.py`.
- End to end (needs the stack and the model): `infrastructure/tests/e2e.sh tests/e2e/test_workspaceui.py`.
- Database isolation:
  `./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_workspaceui.sql`.
