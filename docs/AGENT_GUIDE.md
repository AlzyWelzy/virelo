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
- Each delegation has its own budget: **12 model requests** and **16 tool calls**. The supervisor keeps its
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
| `delegate` | Hands a sub-task to a specialist | Limits above |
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

Agents you build in the web interface (agent builder, departments) are planned; see ROADMAP.md.
