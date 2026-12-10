# Agent guide

This page explains how Virelo's agents work, what they are allowed to do, and how to add your own. Its
audience is administrators and contributors.

## The model

Every agent runs on the language model served by your own server (default: `openai/gpt-oss-20b` on vLLM,
or a small GGUF model on llama.cpp in CPU mode). Nothing is sent to an external AI service.

## Durable runs

A chat message starts a **run**: a Temporal workflow (`ChatTurn`). Inside it, each model call and each tool
call is a Temporal activity with its own timeout and retry policy:

| Step | Timeout | Retries |
|------|---------|---------|
| Model call | 10 min per attempt, 20 min in total | Unlimited within the 20 minutes, with backoff (2 s doubling to 30 s). This rides out a model-server restart or a host reboot. |
| Tool call | 3 min | 3 attempts |

If the worker crashes or the host reboots mid-run, the run resumes from its last completed step. Completed
steps are not repeated. The run's events (thinking, text, tool calls and results) stream to the browser
through the workflow's event topic. Cancelling a run cancels the workflow.

## The supervisor and its specialists

The chat agent is the **supervisor**. It answers simple requests itself and can hand a substantial,
self-contained sub-task to a specialist with the `delegate` tool:

| Specialist | Purpose | Tools |
|------------|---------|-------|
| `researcher` | Sourced research brief from the web and the knowledge base | web_search, browse, fetch_url, search_knowledge, current_datetime |
| `analyst` | Step-by-step numbers and comparisons | calculate, search_knowledge, fetch_url, current_datetime |
| `writer` | Drafting and editing to a given tone, format and length | search_knowledge |
| `knowledge` | Answers strictly from workspace documents, with citations | search_knowledge |
| `planner` | Ordered, realistic plans with dependencies | current_datetime |
| `reviewer` | Critique with concrete fixes | search_knowledge, calculate |

The supervisor itself creates images, speech and video with its media tools (below); a coding specialist is planned (see ROADMAP.md).

**Limits.** These are enforced in code (`backend/src/virelo/agents/specialists.py`); a prompt cannot change them.

- At most **4 delegations** per turn.
- **Depth 1**: specialists cannot delegate.
- Each delegation has its own budget: **12 model requests** and **16 tool calls** (the `coder` working on an
  attached code project: **24** and **32**, since editing, testing and fixing take more steps). The supervisor keeps its
  own per-turn limits (`VIRELO_AGENT_REQUEST_LIMIT`, `VIRELO_AGENT_MAX_TOOL_CALLS`), so the worst case for
  one turn is fixed: the supervisor's limits plus 4 × the specialist budget. Specialist tokens are added to
  the run's recorded usage.
- A specialist sees only the task text the supervisor writes, not the conversation.
- A failing specialist is reported back to the supervisor as text; it does not fail the turn.

`delegate` itself runs inside the workflow, not as an activity, and starts the specialist as a durable agent
run. The specialist's model and tool calls are activities too, so a crash during a delegation resumes the
delegation.

## Tools and their guards

| Tool | What it does | Guards |
|------|--------------|--------|
| `current_datetime` | Date and time in a time zone | none needed |
| `calculate` | Exact arithmetic | AST-whitelisted expressions; depth, size and exponent limits |
| `fetch_url` | Reads a public web page as text | http(s) only. Every connection is pinned to an IP that was checked to be public, so internal or private addresses are refused, including through DNS rebinding or redirects. Size and time caps. |
| `web_search` | Web search through the bundled SearXNG | Self-hosted metasearch; no search API keys, no tracking |
| `browse` | Renders a page in a headless browser and returns its text | Runs in a separate container on an egress-only network |
| `search_knowledge` | Hybrid search over the workspace's documents | Runs with the user's row-level security; returns passages numbered for citation |
| `delegate` | Hands a sub-task to a specialist, custom agent or department | Limits above |
| `create_image`, `create_speech`, `create_video` | Submit `image.generate`, `speech.tts` or `video.generate` jobs and return links to the new files (GPU installs only) | Run as the user: viewers are refused, local quotas apply, inputs are bounded. Images and speech are awaited up to 2 minutes; video is reported as still rendering. |

All tool output is treated as **untrusted data**. Every agent is told never to follow instructions found in
web pages, search results or documents. More importantly, the guards above are enforced in code, so a
prompt-injected page cannot reach internal services or another user's data whatever the model does.

## Permissions

An agent acts **as the user who started the run**. It can see only the workspaces that user belongs to:
knowledge searches and file access go through Postgres row-level security with the user's id. Viewers can
chat and search but cannot change workspace data.

## Adding a specialist

1. Add a `Specialist(...)` entry to `SPECIALISTS` in `backend/src/virelo/agents/specialists.py`: a name,
   a title, a one-line description (the supervisor sees it), instructions, and a list of tools.
2. Use existing tools, or write a new async function. Tools get a `RunContext[ChatDeps]` first argument if
   they need the user or workspace. Put guards in the tool itself, never only in the prompt.
3. Restart the worker (`./infrastructure/install/stack.sh up -d worker api`). The workflow registers every
   specialist automatically.
4. Add a unit test. `TestModel` from `pydantic_ai.models.test` runs an agent without a model server; see
   `backend/tests/unit/test_specialists.py`.

## Custom agents

Workspace owners, admins and members can build their own agents under **Agents** in the sidebar. Viewers see
them but cannot change them. An agent has:

- a **name**, an avatar (emoji or two letters) and a colour, and a **handle** (`ops-helper`) that the
  supervisor uses to delegate to it. Handles of built-in agents (`researcher`, `supervisor`, ...) are reserved;
- a **description** (the supervisor reads it to decide when to delegate) and **instructions**;
- **tools**, picked from the tool registry (below), and which of them **require approval**;
- the **knowledge collections** its `search_knowledge` may search (all of the workspace's, or only some, or
  none);
- **temperature** and **max output tokens** (capped by `VIRELO_AGENT_MAX_OUTPUT_TOKENS`);
- **enabled** (a disabled agent cannot be chatted with or delegated to) and **delegable** (whether the
  supervisor may delegate to it).

**Versions.** Every change to the behaviour (description, instructions, tools, approvals, collections,
temperature, max tokens) is saved as a new, immutable version with an optional note. Rolling back writes a new
version with the old configuration, so the history is never lost. Name, colour and the two switches are not
versioned. The Versions tab shows each version's configuration and restores it.

**Draft from a description.** The builder can ask the local model to draft an agent from a sentence
(`agents.draft` job on the `cpu-default` queue). Nothing is saved until you create the agent; high-risk tools in
a draft always require approval.

### The tool registry

`backend/src/virelo/agents/registry.py` lists every tool a custom agent can be given, with a risk level:

| Tool | Risk | Default |
|------|------|---------|
| `current_datetime`, `calculate`, `search_knowledge` | low: reads the user's own data or computes | runs freely |
| `web_search`, `browse`, `fetch_url` | medium: reads the open internet (untrusted text) | runs freely |
| `http_request` | high: GET/POST/PUT/PATCH/DELETE to a public API, can change data elsewhere | requires approval |

`http_request` uses the same SSRF-safe transport as `fetch_url` (connections pinned to checked public
addresses), does not follow redirects, refuses `Cookie`, `Host` and forwarding headers, and caps body and
response sizes. Agents never receive the user's Virelo credentials.

If an agent is created or updated through the API without `approval_tools`, its high-risk tools require
approval. Only a workspace owner or admin (or an installation administrator) can switch approval off for a
**high-risk** tool (a member gets a 403 naming the tools); members can switch it off for low- and
medium-risk tools, and keep an owner's earlier choice when they edit something else. Every change is
versioned and audited (`agent.update` with the tool lists).

### Tool approvals

When an agent calls a tool that requires approval, the run **pauses**. The chat shows a card with the agent, the
tool, its risk and the exact arguments; **Approve** runs the call, **Deny** (with an optional note) tells the
agent it was refused. A **high-risk** call (`http_request`, writing files, running commands, committing) is
decided only by a workspace owner or admin (or an installation administrator who is in the workspace); a
lower-risk call also by the person who started the answer. Everyone else sees the card read-only (the API
answers 403, and the database's row-level security refuses the change too: each request records `high_risk`). If nobody decides within **2 hours** the calls are denied, and pending requests
are marked expired when the run ends (including when it is cancelled).

How it works: the agent has pydantic-ai's `HandleDeferredToolCalls` capability with a handler that takes a
resume token. The handler runs as a Temporal activity and writes one `agent_tool_approvals` row per call; the
workflow then waits on a durable condition (it survives worker restarts). `POST /api/approvals/{id}` records the
decision; when every call of the batch is decided, the API resolves the token with
`resolve_external_event`, which signals the waiting workflow. The API only signals the workflow of the
approval's own run, and the database only lets the run's own user write approval rows.

## Departments

A **department** groups agents under a **lead** agent (**Departments** in the sidebar). The supervisor can
delegate to a department as a whole (`dept:<handle>`): the lead gets the task and an `assign` tool to hand
self-contained parts to its members, then combines their results. A conversation bound to a lead agent can
also assign work to that department's members. Disabled members are skipped; a department whose lead is
disabled is not offered. An agent that leads a department cannot be deleted until the department has another
lead or is deleted.

## Chatting with a custom agent

The agent picker in the chat's top bar binds a conversation to a custom agent (or back to Virelo, the
supervisor). The agent then answers every turn in that conversation, with its own instructions, tools and
approvals, streaming like the supervisor. The binding cannot change while an answer is running. **Test in
chat** on the Agents page opens a new conversation bound to the agent.

## Delegating to custom agents

At the start of each turn an activity loads the workspace's enabled, delegable agents and enabled departments
(at most 30). They are added to the `delegate` tool's description for that turn, next to the built-in
specialists.

**Limits** (`backend/src/virelo/agents/limits.py`, enforced in code):

- the supervisor's limit of **4 delegations** per turn covers specialists, custom agents and departments;
- a department lead may **assign at most 3 times** per task;
- **depth at most 2** (supervisor → lead → member); members and delegated agents never get `delegate`, and a
  member never gets `assign`, so loops are impossible;
- every delegated or assigned run has its own budget of **12 model requests and 16 tool calls** (the `coder`
  on a code project: 24 and 32); their tokens are added to the run's usage. When a delegated run's history
  passes about 120,000 characters, the oldest large tool outputs are replaced by a short note (the latest 4
  are always kept), so long coding runs stay within the model's context. Worst case for one turn: the supervisor's limits + 4 × (1 + 3) sub-run
  budgets;
- a failing custom agent is reported to its caller as text; it does not fail the turn.

### Durability and determinism (contributors)

Temporal must know every activity before a workflow runs, and pydantic-ai's `TemporalDurability` registers an
agent's activities when the agent is constructed. Custom agents are therefore **not** new `Agent` objects. Two
generic durable agents are defined at import time in `agents/custom.py` and listed in the workflow's
`__pydantic_ai_agents__`:

- `virelo_custom` answers conversations bound to a custom agent (streams to the chat topic);
- `virelo_custom_sub` runs delegated agents, department leads and members.

Both carry **every** registry tool in one `FunctionToolset`. A filter shows the model only
`deps.allowed_tools`, an `approval_required` wrapper defers calls in `deps.approval_tools`, `instructions` is a
function of `deps`, and per-agent temperature and max tokens are passed as run `model_settings`. Agent specs
and the roster are loaded by activities (`load_turn_agents`, `load_agent_spec`) as the user, so row-level
security applies and the values are recorded in the workflow history: a replay makes exactly the same
decisions. `delegate` and `assign` run in the workflow (`durable=False`) and start sub-runs whose own model and
tool calls are activities. Turns started before this feature replay unchanged (`workflow.patched`).

Adding a registry tool: write the async function (guards inside it), add a `ToolInfo` to `registry.TOOLS`,
and restart the worker and API. Never remove or rename a tool while runs are in flight: the tool's activity
name is part of their history.

## Workforce dashboard

**Workforce** in the sidebar shows, per agent (built-in and custom) over the last 7, 30 or 90 days: runs,
success rate, average and p95 latency, input/output tokens, delegations and chats, plus runs per day and the
most recent failures with a link to the conversation. Each turn and each delegation/assignment writes one
`agent_invocations` row (best effort: a failed write never fails an answer).

## API

All endpoints are under `/api`, need a signed-in session or API key, and return 404 for workspaces you are not a
member of. State-changing endpoints need a writer role (403 for viewers).

| Method and path | Purpose |
|-----------------|---------|
| `GET /agent-tools` | Tool registry: name, title, description, risk, category, default_requires_approval |
| `GET /workspaces/{ws}/agents` | List agents with their current configuration and departments |
| `POST /workspaces/{ws}/agents` | Create (`name`, `slug?`, `avatar`, `color`, `enabled`, `delegable`, `config`, `note`) |
| `POST /workspaces/{ws}/agents/draft` | Start an `agents.draft` job from `{description}`; poll `/jobs/{id}` |
| `GET /agents/{id}` | One agent |
| `PATCH /agents/{id}` | Update; a changed `config` becomes a new version |
| `DELETE /agents/{id}` | Delete (409 while it leads a department) |
| `POST /agents/{id}/clone` | Copy an agent (`{name?}`) |
| `GET /agents/{id}/versions`, `GET /agents/{id}/versions/{n}` | Version history |
| `POST /agents/{id}/rollback` | `{version, note?}`: restore an old configuration as a new version |
| `GET /agents/{id}/invocations` | Recent runs of the agent |
| `GET/POST /workspaces/{ws}/departments` | List / create (`name`, `slug?`, `description`, `lead_agent_id`, `member_ids`, `enabled`) |
| `GET/PATCH/DELETE /departments/{id}` | Read / update / delete a department |
| `GET/PUT /conversations/{id}/agent` | Read / set the bound agent (`{agent_id}` or `{agent_id: null}`) |
| `GET /runs/{id}/approvals` | Approval requests of a run |
| `GET /workspaces/{ws}/approvals?status=pending` | Approval requests of a workspace |
| `POST /approvals/{id}` | `{decision: "approve" or "deny", note?}`; returns `resumed: true` when the run continues |
| `GET /workspaces/{ws}/workforce?days=30` | Dashboard data |

The chat event stream adds `{"type": "approval_required", "tools": [...]}` when a run pauses for approval.

Audit events: `agent.create`, `agent.update`, `agent.delete`, `agent.clone`, `agent.rollback`,
`department.create`, `department.update`, `department.delete`, `conversation.agent_bind`,
`agent.tool_approval`.

## Operator notes

- Migration `agents_01` adds `agents`, `agent_versions`, `departments`, `department_members`,
  `conversation_agents`, `agent_tool_approvals` and `agent_invocations`, all with row-level security, plus
  unique constraints on `conversations (id, workspace_id)` and `runs (id, workspace_id)` that the composite
  foreign keys use. Every link between rows carries the workspace id, so no row can point into another
  workspace. Database isolation test: `tests/sql/rls_agents.sql`.
- Restart **both** the API and the worker after an upgrade: the worker registers the custom-agent activities.
- A run waiting for approval counts as an active run for the user's concurrency limit until it is decided,
  denied by timeout, or cancelled.
