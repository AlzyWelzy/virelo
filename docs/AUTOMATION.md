<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Automations

Automations are workflows you draw in the web app (**Automations** in the sidebar): steps (nodes) connected by
arrows (edges). A workflow starts at a trigger, such as a button, a schedule or a webhook. From there it runs
steps such as searching the web, asking an agent, calling an API, waiting for a person to approve, and
sending an email. Each run is durable: it is a Temporal workflow, so it survives a worker restart or a host
reboot and resumes where it was.

This page is for workspace members who build automations, for operators, and for integrators who use the API.

## Concepts

- **Automation**: a named workflow in a workspace. Its graph is stored as **versions**. Every save that
  changes the graph creates a new, immutable version. A run always executes the version that was current
  when it started.
- **Graph**: JSON `{"nodes": [...], "edges": [...]}`. Every node has:
  - an `id` (lowercase letters, digits and `_`), which templates use to refer to its output;
  - a `type` and a type-specific `config`;
  - optional `retries`, `timeout_s`, `continue_on_error` and `for_each`.

  An edge goes from `source` to `target`. Edges that leave a branching node carry a `branch`. The graph must
  be acyclic. To repeat a step, use **for each**.
- **Run**: one execution of an automation. It records the trigger input and, for every node, its status,
  attempts, rendered input, output and error. This is the run history.
- **Enabled**: schedule and webhook triggers fire only while the automation is enabled. Members can always
  start manual and test runs.

## Node types

| Type | What it does | Output (`nodes.<id>.output`) |
|------|--------------|------------------------------|
| `trigger.manual` | Run by hand (Run / Test run, or the API) with optional JSON input. | `{input, body, headers, query}` |
| `trigger.schedule` | Cron schedule (five fields, IANA time zone) while enabled. Implemented as a Temporal Schedule. | `{scheduled_at}` |
| `trigger.webhook` | `POST /api/hooks/<secret token>` while enabled. | `{body, headers, query, received_at}` |
| `agent.run` | Runs the chat assistant (`assistant`) or a built-in specialist from `agents/specialists.py` (for example `researcher`, `writer`) on a templated prompt. It runs unattended, with the agent's normal tools and limits. | `{text, usage}` |
| `tool.web_search` | Searches the bundled SearXNG. | `{query, results[{title,url,snippet,published}], count, text}` |
| `tool.fetch_url` | Reads a public web page as text. Internal addresses are refused. | `{url, status, title, text}` |
| `knowledge.search` | Searches the workspace knowledge base (`search`), or lists documents added in the last N hours (`recent`), optionally in one collection. | `{results, count, text}` |
| `job.submit` | Starts a background job with templated input, and waits for it to finish. Only the kinds `POST /workspaces/{id}/jobs` accepts (image, video, speech, render and brand jobs); kinds that belong to a feature's own page (imports, exports, indexing, social, evaluations, ...) are refused when the workflow is saved, and a saved workflow that still uses one fails its run with the reason. | `{job_id, status, output, error}` |
| `condition` | Evaluates an expression and follows the `true` or the `false` edges. | `{result}` |
| `transform` | Builds text, or JSON (`output: "json"`), from a template. | `{text}` or `{value, text}` |
| `http.request` | Calls a public HTTP API. Methods: GET, POST, PUT, PATCH, DELETE, HEAD. JSON or text body. | `{status, url, headers, body, json?}` |
| `email.send` | Emails workspace members only. `me` means the person the run acts for. | `{sent_to, subject}` |
| `notify` | Notifies workspace members. Virelo has no in-app notification centre yet, so this is delivered by email. | `{notified, channel, title}` |
| `approval` | Pauses the run until a workspace member approves or rejects, or the timeout passes (then it rejects or fails, as configured). Can email the workspace's writers. | `{status, approved, decided_by, comment}` |
| `delay` | Waits (a durable timer). | `{waited_seconds}` |

Edges from a `condition` must be labelled `true` or `false`. Edges from an `approval` may be labelled
`approved` or `rejected`; an unlabelled edge means `approved`.

## Execution

- The run starts at its trigger node. Any other trigger nodes are skipped.
- A node runs once every incoming edge is decided and at least one of them was taken. Independent branches
  run in parallel, and branches join again. A merge after a condition runs with whichever side ran. A node
  none of whose inputs was taken is **skipped**, and so is everything after it.
- **Retries and timeouts** apply per node. Defaults depend on the type: search and fetch nodes retry twice;
  most others do not retry. Retries back off exponentially. Only transient failures are retried (network
  errors, HTTP 5xx, model server errors); invalid input fails at once.
- **Failure** of a node fails the run and cancels whatever is still running, unless the node has
  `continue_on_error`. In that case the run goes on along its outgoing edges. Conditions and approvals cannot
  use `continue_on_error`: a failed or timed-out approval never leads down the approved path.
- **for each**: an expression that yields a list (or an object, whose entries become
  `{key, value}`). The node runs once per item, with `item` and `index` available to its templates. Its
  output is `{items: [...], count, text}`. A loop has at most 25 items, and a run executes at most 300 node
  executions in total (see Limits).
- **Cancel** stops the workflow: in-flight steps are cancelled, pending approvals are closed, and the run is
  recorded as `cancelled`. **Re-run** starts a new run of the same version with the same trigger input.
- Node outputs are stored in Postgres, not in the Temporal history, so large outputs do not bloat the
  history. A node that already succeeded is never executed again after a worker crash. Emails are queued in
  the same transaction that records the node's success, so a retry cannot send them twice.
- Agent nodes run the agent inside the run's workflow, so every model and tool call is itself a durable
  activity. Job nodes run the job as a child workflow. The run waits for it, but the job keeps its own
  queue and quotas.

## Templates and expressions

Text fields of nodes are templates. Jinja2 runs in a locked-down sandbox
(`backend/src/virelo/automation/templating.py`):

```
Hello {{ trigger.input.name | default('there') }}, the search found {{ nodes.search.output.count }} results:
{% for r in nodes.search.output.results %}- {{ r.title }} ({{ r.url }})
{% endfor %}
```

Available data:

- `trigger`: the run's input.
- `nodes.<id>.output` and `nodes.<id>.status` of every earlier node.
- `item` and `index` inside a loop.
- `run` (`id`, `trigger`, `started_at`, `automation`), `workspace` (`id`, `name`), `me` (`email`, `name`).
- `now`, `today`.
- `secrets.NAME`, in HTTP request nodes only (see below).

The sandbox:

- allows no attribute access beyond data keys and a few harmless string, list and dict methods;
- allows no `str.format` or `%` formatting, macros, includes or imports;
- allows loops nested at most two deep and `range()` of at most 1,000 items;
- caps string repetition and exponents;
- caps output at 200,000 characters;
- stops a render after 2 seconds (a trace hook checks the deadline as the template runs).

A template cannot run code or reach Python internals. Template output is never rendered again, so data from
a webhook cannot inject template code.

**Conditions** and **for each** use a small expression language. It has its own parser and evaluator, with
no `eval` and no attribute access:

```
nodes.search.output.count > 0 and not contains(lower(trigger.body.title), "draft")
```

| Kind | Available |
|------|-----------|
| Operators | `and`, `or`, `not`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `not in`, `+`, `-`, `*`, `/`, `%` |
| Literals | numbers, strings, `true`/`false`/`null`, lists |
| Access | `a.b` and `a[0]` (a missing key gives `null`) |
| Functions | `len`, `lower`, `upper`, `trim`, `str`, `int`, `float`, `bool`, `abs`, `min`, `max`, `round`, `contains`, `startswith`, `endswith`, `empty` |

## Secrets

Workspace owners and admins store secrets under **Automations → Secrets**: a name such as `GITHUB_TOKEN`, a
value, and the **allowed hosts** it may be sent to (`api.github.com` or `*.example.com`). The value is
encrypted at rest (AES-GCM, key derived per workspace) and is never returned by the API.

- Secrets can be used only in **HTTP request** nodes, as `{{ secrets.NAME }}` in the URL, headers or body.
  Validation refuses them in any other node, so they never reach an agent prompt, an email or a transform
  output.
- Every secret a request reads must allow the request's host, and the request must use `https://`.
  Otherwise the node fails before anything is sent. If a redirect leaves the original origin, the request's
  headers are dropped.
- Run history shows `[secret]` in place of any header, URL path and query, or body whose template read a
  secret (also when the template transformed it, for example `|urlencode`), shows only "details hidden" for
  errors in such templates, and redacts secret values anywhere else they appear.
- Anyone who can edit automations (owners, admins, members) can *use* a secret, towards its allowed hosts.
  Treat that as the boundary when you choose the hosts.

## Who can do what

| Action | Owner / admin | Member | Viewer | Not in the workspace |
|--------|---------------|--------|--------|----------------------|
| See automations, versions, runs, approvals | yes | yes | yes | 404 |
| Create, edit, delete, enable, run, cancel, re-run | yes | yes | 403 | 404 |
| Approve or reject | yes | yes (not high-risk) | 403 | 404 |
| See secret names and hosts / use secrets | yes | yes | 403 | 404 |
| Create, change, delete secrets | yes | 403 | 403 | 404 |

**High-risk approvals.** An approval step from which an `http.request` step can be reached (on either
branch) is high-risk: only workspace owners and admins (and installation administrators who are in the
workspace) can approve or reject it. Members still see it; the API answers 403 and row-level security refuses
the change (`automation_approvals.high_risk`, set when the request opens). Other approvals are unchanged.

**Run as.** Manual and test runs act as the person who starts them. Schedule and webhook runs act as the
person who last changed the graph or enabled the automation (shown in the editor as "Triggered runs act
as …"). Knowledge search, member lookups and job submission use that person's row-level security, and fail
once they are no longer an owner, admin or member of the workspace.

The database enforces the same rules: every automation table has row-level security for SELECT, INSERT,
UPDATE and DELETE. Run steps, approval requests and versions can only be written by the engine (system
context), so nobody can plant a "succeeded" step to skip an approval. Every child row references its parent
through a composite `(id, workspace_id)` foreign key, so no row can point into another workspace. See
`tests/sql/rls_automation.sql`.

## Triggers in detail

**Schedule.** A five-field cron expression (`0 7 * * 1-5`, or `@daily`) in an IANA time zone. Schedules may
not fire more often than every 5 minutes (configurable). Enabling an automation creates the Temporal Schedule
`automation-<id>`; disabling, deleting or removing the trigger deletes it. Overlapping firings are skipped,
and firings missed during downtime are not caught up. Each firing checks again that the automation is still
enabled and still has the trigger, so a stale schedule cannot run anything.

**Webhook.** Enabling an automation that has a webhook trigger creates a secret URL
`https://<your host>/api/hooks/whk_…`. It is shown **once**; only its SHA-256 hash is stored. You can rotate
or revoke it in the editor.

- Only POST is accepted. The body can be up to 64 KiB of JSON, form data or text. `NaN` and `Infinity` are
  not JSON and are refused (400).
- Headers whose name contains `token`, `secret`, `key`, `auth`, `password`, `session` or `cookie` (for
  example `X-Gitlab-Token`) are not stored in the trigger payload, which every workspace member can read.
- Unknown tokens, disabled automations and automations without a webhook trigger all get the same 404.
- Requests are rate-limited per client address (120 a minute) and per automation (30 a minute). An
  automation has at most 5 active runs, and a workspace at most 20.
- The response is `202 {"run_id", "status": "queued"}`.
- Send an `Idempotency-Key` header (1 to 200 printable ASCII characters, no spaces) to make retries safe: a
  second delivery with the same key to the same automation within 24 hours starts no new run and returns
  `200 {"run_id", "status", "duplicate": true}` with the first run's id and current status. A malformed key
  gets 400. Repeats don't count toward the per-automation rate limit. The key is stored in the run's trigger
  payload as `idempotency_key`.

The token sits in the URL path, so keep proxy access logs private. If the URL leaks, rotate it.

```
curl -X POST -H 'Content-Type: application/json' -d '{"event":"push"}' https://virelo.example.org/api/hooks/whk_...
```

## Limits

Limits are enforced in code. Operators can change them with environment variables on the API and worker
containers.

| Variable (`VIRELO_AUTOMATION_…`) | Default | Meaning |
|---|---|---|
| `MAX_NODES` / `MAX_EDGES` | 60 / 150 | Graph size |
| `MAX_PARALLEL` | 8 | Nodes of one run executing at once |
| `MAX_LOOP_ITEMS` | 25 | Items per `for each` |
| `MAX_STEP_EXECUTIONS` | 300 | Node executions per run (loops included) |
| `MAX_RUN_SECONDS` | 604800 (7 days) | Wall-clock limit of a run, approvals and delays included |
| `MAX_NODE_TIMEOUT_S` / `MAX_RETRIES` | 3600 / 5 | Per-node caps |
| `MAX_DELAY_SECONDS` / `MAX_APPROVAL_SECONDS` | 7 days | Longest delay / approval timeout |
| `MAX_ACTIVE_RUNS_PER_AUTOMATION` / `…_PER_WORKSPACE` | 5 / 20 | Admission control |
| `MAX_AUTOMATIONS_PER_WORKSPACE` | 200 | |
| `MAX_EMAILS_PER_RUN` | 20 | Across email and notify nodes |
| `WEBHOOK_PER_MINUTE` / `WEBHOOK_PER_IP_PER_MINUTE` | 30 / 120 | Webhook rate limits |
| `MIN_SCHEDULE_INTERVAL_MINUTES` | 5 | Most frequent schedule |
| `MAX_TRIGGER_PAYLOAD_BYTES` | 65536 | Run input / webhook body |

A run reads the values the workflow depends on once, when it starts, and keeps them in its Temporal history.
Changing a limit and restarting the worker therefore cannot make an in-flight run replay differently.

## Built-in templates

- **Daily web research digest**: at 07:00, search the web, have the `researcher` specialist write a sourced
  digest, and email it to you.
- **Summarize new knowledge documents**: at 18:00, list documents added in the last 24 hours. If there are
  any, the `writer` specialist summarizes them and the summary is emailed to you.
- **Webhook → agent → email**: the assistant explains an incoming webhook event in plain language and
  emails you.

Creating an automation from a template copies the graph. Edit the query, schedule and time zone to suit.

## Operator notes

- The worker registers the `AutomationRun` workflow and its activities (`backend/src/virelo/worker.py`). No
  new container or service is needed.
- Schedules live in Temporal: `temporal schedule list` shows `automation-<id>` entries, and the Temporal UI
  (`/ops/temporal`) shows runs as `automation-run-<id>`.
- If enabling an automation cannot reach Temporal, the editor shows a schedule error. Save or toggle it again
  to retry.
- Outbound requests (`http.request`, `tool.fetch_url`, agent `fetch_url`) use an SSRF-safe transport. Every
  connection is pinned to an address that was checked at connect time, DNS rebinding included, and redirects
  are checked hop by hop. `tool.fetch_url` and the agents' `fetch_url` reach public addresses only.
  `http.request` follows the outbound-URL rule shared with webhooks (`virelo.security.outbound`): a public
  host must use `https://`; `http://` is allowed only for a host on your local network (all of its addresses
  RFC 1918 or unique-local IPv6, for example a home automation server). Loopback, link-local, metadata,
  CGNAT, reserved and NAT64/6to4-embedded forms of them, and the networks of Virelo's own containers are
  always refused. A literal URL is checked when the workflow is saved (422); a URL built from a template is
  checked when the step runs, and a refusal fails the step with the reason.
- Emails go through the outbox and the existing email workflow, so they need email delivery to be
  configured (see `administration.md`).

## API

All endpoints are under `/api`. They take a session cookie (state-changing requests are Origin-checked) or
an API key (`Authorization: Bearer vk_…`).

| Method and path | Purpose |
|---|---|
| `GET /automation/node-types` | Node catalogue: JSON schema and defaults of each config, agents, job kinds and limits |
| `GET /automation/templates` | Built-in templates |
| `POST /automation/validate` `{graph}` | `{ok, problems[{node_id, edge_id, field, message}]}` |
| `GET /workspaces/{ws}/automations` | List, with last run, validity and trigger kinds |
| `POST /workspaces/{ws}/automations` `{name, description?, template_id? \| graph?}` | Create (201). Starts disabled. |
| `GET /automations/{id}` | Detail: current graph, problems, triggers, `run_as_email`, `next_runs` |
| `PUT /automations/{id}` `{name?, description?, graph?, note?}` | Update. A changed graph creates a new version. |
| `DELETE /automations/{id}` | Delete. Cancels active runs and removes the schedule. |
| `GET /automations/{id}/versions`, `GET /automations/{id}/versions/{v}` | Version history |
| `POST /automations/{id}/enabled` `{enabled}` | Enable or disable triggers. The first enable with a webhook trigger returns `webhook_url` and `webhook_token` once. |
| `POST /automations/{id}/webhook-token`, `DELETE …` | Rotate (returns the new URL once) or revoke the webhook URL |
| `POST /automations/{id}/runs` `{input?, test?}` | Start a manual or test run (201) |
| `GET /automations/{id}/runs?limit=&status=` | Run history |
| `GET /automation-runs/{run}` | `{run, steps, approvals, graph}` |
| `GET /automation-runs/{run}/events` | Server-Sent Events: the run detail whenever it changes, until the run ends |
| `POST /automation-runs/{run}/cancel`, `POST /automation-runs/{run}/rerun` | Cancel; re-run (201) |
| `GET /workspaces/{ws}/automation-approvals?status=pending` | Approval requests |
| `POST /automation-approvals/{id}/decide` `{approve, comment?}` | Approve or reject (409 if already decided or expired) |
| `GET /workspaces/{ws}/automation-secrets` | Secret names and allowed hosts (writers) |
| `PUT /workspaces/{ws}/automation-secrets/{NAME}` `{value?, allowed_hosts[]}` | Create, or change the value and/or hosts (owners/admins) |
| `DELETE /workspaces/{ws}/automation-secrets/{NAME}` | Delete (owners/admins) |
| `POST /hooks/{token}` | Webhook trigger. No session: the token is the credential. |

These actions are audited:

- `automation.create`, `automation.update`, `automation.delete`
- `automation.enable`, `automation.disable`
- `automation.webhook_rotate`, `automation.webhook_revoke`
- `automation.run`, `automation.run_cancel`
- `automation.approval_decide`
- `automation.secret_set`, `automation.secret_delete`

## Not built yet

These parts of spec §15 are not built yet:

- pausing and resuming a whole run (an approval node is the supported way to pause);
- event triggers from inside Virelo (for example "document added"); poll with a schedule and
  `knowledge.search` in `recent` mode instead;
- GitHub and incoming-email triggers (a GitHub webhook can call the webhook trigger);
- dedicated model, image, video, voice, browser and database nodes; use `agent.run`, `job.submit` or
  `http.request`;
- in-app notifications (`notify` sends email);
- signed (HMAC) webhooks.
