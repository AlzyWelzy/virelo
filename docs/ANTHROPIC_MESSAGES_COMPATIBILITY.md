# Anthropic Messages compatibility

The [model gateway](MODEL_GATEWAY.md) serves Anthropic's Messages API under `https://<your-server>/anthropic`.
Clients append `/v1/messages`, so set `ANTHROPIC_BASE_URL=https://<your-server>/anthropic`. Claude Code uses it.

The models behind the aliases are open-weight models (gpt-oss-20b on the reference server), not Claude models.

## Endpoints

| Method and path | Notes |
| --- | --- |
| `POST /anthropic/v1/messages` | Messages, streamed or not. Chat aliases only. |
| `POST /anthropic/v1/messages/count_tokens` | Token count for a Messages request. |
| `GET /anthropic/v1/models` | The chat aliases your key may use, in Anthropic's list format. |

## Keys

Send the key either way; the gateway accepts both:

- `x-api-key: vk_...` (what `ANTHROPIC_API_KEY` sends);
- `Authorization: Bearer vk_...` (what `ANTHROPIC_AUTH_TOKEN` sends).

## How it works

The model server (vLLM on GPU, llama.cpp on CPU) implements the Messages API itself. The gateway checks the key,
replaces the alias in `model` with the served model's name, and forwards the request. It does not translate
Messages into another protocol. Alias defaults other than `reasoning_effort` are set only when the request does
not set them; `reasoning_effort` is not applied to Messages requests.

## What is verified

- `backend/tests/e2e/test_gateway.py` (vLLM, gpt-oss-20b): a plain request; streaming (`message_start` through
  `message_stop`); tool use with `tool_choice: any`; `count_tokens`; the model list.
- Claude Code 2.1.337 passed 3 of 3 runs of the test task with the settings `virelo connect claude` writes
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)).
- On CPU installations the llama.cpp server was only checked to answer `/v1/messages` and
  `/v1/messages/count_tokens`.

## Not supported, or not verified

- **Server tools that Anthropic runs** (web search, web fetch, code execution and the like) cannot run here.
  Unlike the Responses API, the gateway does not remove them: what happens depends on the model server.
- **Thinking**: passed to the model server. How it is shown depends on the model and server; it is not covered
  by the tests.
- **Images**: the default chat model is text only. With Gemma 4 configured for image input
  ([models.md](models.md#alternative-gemma-4-26b-a4b)), base64 `image` blocks were tested and work.
- **PDFs, prompt caching, batches, the Files API**: not tested, and there is no `/v1/messages/batches` or
  Files endpoint.
- Anthropic-specific headers such as `anthropic-beta` are not acted on by the gateway.

## Errors

Anthropic's shape: `{"type": "error", "error": {"type", "message"}}`, with the statuses in
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#errors). `429` and `503` carry `Retry-After`.

## Examples

`vk_...` stands for your own **Models only** key.

```sh
curl -s https://<your-server>/anthropic/v1/messages \
  -H "x-api-key: vk_..." -H "anthropic-version: 2023-06-01" -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "max_tokens": 256,
       "messages": [{"role": "user", "content": "Name three sorting algorithms."}]}'
```

Streaming:

```sh
curl -sN https://<your-server>/anthropic/v1/messages \
  -H "x-api-key: vk_..." -H "anthropic-version: 2023-06-01" -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "max_tokens": 256, "stream": true,
       "messages": [{"role": "user", "content": "Count to five."}]}'
```

Tool use:

```sh
curl -s https://<your-server>/anthropic/v1/messages \
  -H "x-api-key: vk_..." -H "anthropic-version: 2023-06-01" -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "max_tokens": 512, "tool_choice": {"type": "any"},
       "messages": [{"role": "user", "content": "What is the weather in Oslo?"}],
       "tools": [{"name": "get_weather", "input_schema": {"type": "object",
         "properties": {"city": {"type": "string"}}, "required": ["city"]}}]}'
```

Token count:

```sh
curl -s https://<your-server>/anthropic/v1/messages/count_tokens \
  -H "x-api-key: vk_..." -H "anthropic-version: 2023-06-01" -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "messages": [{"role": "user", "content": "Hello"}]}'
```

For Claude Code, see [CLAUDE_CODE_SETUP.md](CLAUDE_CODE_SETUP.md).
