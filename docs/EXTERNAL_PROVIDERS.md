<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# External AI providers (bring your own key)

Virelo runs its models on your own hardware. A workspace can also use an **external** model provider with
**its own API key**: an OpenAI-compatible server, OpenAI, Anthropic, Google (Gemini API), Mistral or
OpenRouter. This is decision D-29 in [TECHNICAL_DECISIONS.md](TECHNICAL_DECISIONS.md).

The feature is **off by default**. Nothing external can be reached until an administrator switches it on,
and the local model stays the default everywhere, even then. Virelo adds no provider of its own: it has no
default key, no proxy, no account with any provider and no telemetry. Requests go straight from your server
to the provider the workspace configured, under the workspace's own account and that provider's terms.

This page is for operators (first part), workspace owners and users (second part) and API users (third part).
The privacy implications are summarised in [Privacy](#privacy).

## For operators

### Switching it on

Admin console → **External AI** (`/admin/external-ai`), superadmins only:

- **Allow external AI providers**: the installation switch. While it is off:
  - nothing is sent to any external provider: chats, agents, evaluations and key tests refuse with a clear
    message (HTTP 409, code `external_ai_disabled` or `external_model_unavailable`);
  - workspaces cannot add keys, change keys or URLs, or test keys;
  - keys that workspaces already stored are **kept, encrypted, but inert**. They are not deleted. Owners can
    still rename, disable or remove providers;
  - a workspace default that points at an external model falls back to the local model, and says why.
  Switching it off takes effect for the next model request, including requests inside a run that has
  already started: the key is loaded and the switch re-checked for every request.
- **Allowed providers**: which provider types workspaces may add and use. Removing one stops its use at once
  (existing providers of that type stay stored but cannot be used).
- **Local servers**: OpenAI-compatible base URLs must resolve to public addresses (see
  [Network safety](#network-safety)). To let workspaces use a model server on your own network, list its
  exact host, optionally with `:port` (for example `llm.lan` or `10.0.0.12:8000`). Nothing is listed by
  default. Plain `http://` is accepted only for these hosts. The fixed providers (OpenAI, Anthropic, Google,
  Mistral, OpenRouter) never get this allowance.

The page also shows how many providers and models are configured, in how many workspaces, and external
token usage over the last 30 days per model. It never shows keys.

The setting is stored in `system_settings` under the key `external_ai`:
`{"enabled": false, "allowed_kinds": [...], "private_hosts": [...]}`. Every change is audited as
`admin.external_ai_update` with the values before and after.

### Network safety

All provider traffic uses an HTTP client whose connections are checked when they are opened: the host is
resolved, every address must be public (no loopback, private, link-local, metadata or other internal
ranges), and the connection is pinned to the checked address so DNS rebinding cannot redirect it. Redirects
are not followed and proxy environment variables are ignored. The fixed providers' endpoints are built in
and cannot be changed (the database refuses a base URL for them). An OpenAI-compatible base URL is checked
when it is saved and again on every connection; it may not contain credentials, a query or a fragment.

The only exception is the administrator's list of local servers above, which applies to OpenAI-compatible
providers only.

### Keys

- Keys are **write-only**. They are encrypted with AES-256-GCM (`virelo.security.crypto`) under a per-provider
  purpose (`ext-ai-key:<workspace>:<provider>`), so one provider's key cannot be decrypted as another's, and a
  database dump alone does not reveal them (the master key is outside the database).
- The API and the web app never return a key; they show whether one is set and its last four characters.
- Keys are not written to logs, audit records, job records, error messages or Temporal workflow history.
  Provider error messages are scrubbed of anything that looks like a key before they are stored or shown.
- A key is decrypted only inside the worker activity that sends a request, as the run's user (row-level
  security), and only for that request.
- Deleting a provider deletes its key. Deleting a workspace deletes its providers and keys.

### Usage, quotas and limits

- Usage is recorded in `usage_events` (`kind = llm_tokens`) like local usage, with the model recorded as
  `ext:<provider type>:<model>` (for example `ext:openai:gpt-4o-mini`), per run or per job.
- The installation's quotas apply unchanged: the daily token allowance and the concurrent-run limit count
  external tokens as well. Virelo does not know your provider's prices or limits; set budgets at the provider.
- Provider errors are not retried by Virelo's durable execution (the provider SDK may retry a failed request
  a couple of times). A rejected key (401/403), rate limiting (429), an unknown model (404), a used-up quota,
  a timeout or a connection failure ends the answer with one clear sentence, for example
  “OpenAI rejected the API key (HTTP 401). Check the key in the workspace's AI provider settings.”

### What does not change

The local model serves everything that is not explicitly pointed at an external model. In a chat on an
external model, the built-in specialists the supervisor delegates to (research, coding and so on) still run
on the local model; custom agents run on their own configured model. Embeddings, reranking, speech, images
and video always run locally.

## For workspace owners and users

### Adding a provider

Workspace → **AI providers** (`/w/<workspace>/ai-providers`). Owners and admins can:

1. **Add provider**: choose the type, give it a name, enter the API key (and, for an OpenAI-compatible
   server, its base URL, for example `https://models.example.org/v1`). An OpenAI-compatible server without
   authentication needs no key.
2. **Test**: runs in the background. It lists the provider's models (shown as suggestions) and, if the
   provider has a model configured, sends one tiny request (“Say OK”, at most 32 output tokens). The result
   and any error are shown on the provider.
3. **Add models**: the model names this workspace may use (OpenRouter names include the upstream provider,
   for example `vendor/model`). Each model can be tested, disabled or removed.
4. Optionally choose a **default model** for new chats in the workspace.

Members and viewers see the providers and models (to choose them) but cannot add, change or test keys.
Members can choose a conversation's model; viewers cannot.

### Choosing a model

- **Chat**: the model menu next to the agent menu chooses the conversation's model: the workspace default,
  the local model, or one of the workspace's external models. External models carry an **External** badge.
  The order is: the conversation's own choice, then the model of the custom agent the conversation is bound
  to, then the workspace default, then the local model. An explicit choice (conversation or agent) that cannot
  be used right now is refused with the reason rather than silently replaced; switch the conversation to the
  local model to continue. An unusable workspace default falls back to the local model.
- **Custom agents**: the agent builder's *Model* setting. A chat with the agent, or a delegation to it, then
  uses that model.
- **Evaluations**: *Run an evaluation* can run a chat, specialist or agent target on a workspace model.

### The one-time acknowledgement

Before a user's first request to any external model, Virelo asks them to confirm once that their messages
then leave the server (see below). Until they do, chats and evaluations on an external model are refused
with HTTP 409, code `external_ai_ack_required`. The same holds for regenerating an answer, for a custom
agent the assistant delegates to, for department members and for evaluations of an agent whose own model is
external: such an agent answers "could not run" instead of reaching the provider. The confirmation is stored
per user and audited.

## Privacy

When a conversation, agent or evaluation uses an external model, **the following leave your server and are
sent to that provider**:

- the user's messages and the conversation history sent with each request;
- the agent's or assistant's instructions (system prompt);
- tool definitions and tool results, which may include excerpts from workspace files and knowledge, web
  pages that were read, and code;
- the evaluation cases and expected answers sent as prompts, for evaluations.

The provider handles this data under its own terms and retention rules, for the account that owns the key.
Virelo does not send anything else: no user identifiers, e-mail addresses or telemetry. Requests carry a
`User-Agent` of `Virelo/<version> (self-hosted; bring-your-own-key)`.

What stays on the server: keys (encrypted), every answer (stored like local answers), files, knowledge
indexes, embeddings and all other models.

Owners who need everything to stay on the server can simply not add providers; administrators can keep the
installation switch off (the default) or allow only an OpenAI-compatible server on their own network.

## For API users

All endpoints are under `/api`, use the session cookie or an API key, and return 404 for workspaces you are
not a member of.

| Method and path | Who | What |
| --- | --- | --- |
| `GET /external-ai/status` | any user | `enabled`, `allowed_kinds`, provider types, whether you `acknowledged`, the local model name |
| `POST /external-ai/acknowledge` | any user | the one-time acknowledgement |
| `GET /workspaces/{ws}/ai-providers` | members | providers with `key_set`, `key_hint`, status, models; `can_manage` |
| `POST /workspaces/{ws}/ai-providers` | owners, admins | `{kind, name, base_url?, api_key?, models?}`; 409 `external_ai_disabled` / `external_ai_kind_not_allowed` |
| `PATCH /ai-providers/{id}` | owners, admins | `{name?, base_url?, api_key?, enabled?}`; changing the key or URL or enabling needs the switch on |
| `DELETE /ai-providers/{id}` | owners, admins | deletes the provider, its key and models |
| `POST /ai-providers/{id}/test` | owners, admins | `{model?}`; 202 with a job of kind `external_ai.test` |
| `POST /ai-providers/{id}/models` | owners, admins | `{model, label?}` |
| `PATCH`, `DELETE /ai-models/{id}` | owners, admins | `{label?, enabled?}` |
| `GET /workspaces/{ws}/ai-models` | members | the model list for pickers: `local`, `models[]` (with `available` and the reason if not), `default_model_id` |
| `PUT /workspaces/{ws}/ai-settings` | owners, admins | `{default_model_id: id or null}` |
| `GET`, `PUT /conversations/{id}/model` | members (PUT: not viewers) | `{model: "default" or "local" or a model id}`; returns `selection`, `effective`, `error` |
| `GET`, `PUT /admin/external-ai` | superadmins | the installation setting and statistics |

Custom agents take `config.model_id`; evaluation runs take `target.model_id`. `POST
/conversations/{id}/messages` returns 409 with code `external_model_unavailable` or
`external_ai_ack_required` when the conversation's external model cannot be used. A chat run's `model` is
`ext:<type>:<model>` for an external model.

Audit actions: `external_ai.provider_create`, `external_ai.provider_update`, `external_ai.provider_delete`,
`external_ai.provider_test`, `external_ai.model_add`, `external_ai.model_update`, `external_ai.model_delete`,
`external_ai.workspace_default`, `external_ai.conversation_model`, `external_ai.acknowledge` and
`admin.external_ai_update`. None contains a key.

## Implementation notes

- Tables (migration `byok_01`): `ext_ai_providers`, `ext_ai_models`, `ext_ai_workspace_settings`,
  `ext_ai_conversation_models`, `ext_ai_acknowledgements`, all with row-level security: members read,
  owners and admins write, members choose a conversation's model as themselves, viewers change nothing, and
  each user sees only their own acknowledgement. Every cross-table reference is a composite foreign key that
  includes the workspace, so a row can never point at another workspace's provider, model or conversation.
  Tested by `tests/sql/rls_byok.sql`.
- Models are Pydantic AI's own classes (`OpenAIChatModel`, `AnthropicModel`, `GoogleModel`, `MistralModel`,
  `OpenRouterModel`). The choice travels in the Temporal workflow input as a reference
  `byok:<type>:<provider id>:<model>`. Workflow code resolves it to a stand-in with no key and no network
  (Pydantic AI sends model requests from activities only); the model activity resolves it as the run's user,
  re-checks the switch, decrypts the key and builds the real model. So the key never enters workflow
  history. Code: `backend/src/virelo/byok/`.
- Tests: `backend/tests/unit/test_byok_*.py` (mocked HTTP for every provider type, and the real chat workflow
  on a local Temporal dev server against a mock provider) and `backend/tests/e2e/test_byok.py`, which uses
  the stack's own model server as an OpenAI-compatible provider. No test contacts an external provider.
