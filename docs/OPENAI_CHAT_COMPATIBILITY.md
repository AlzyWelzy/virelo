# OpenAI Chat Completions compatibility

The [model gateway](MODEL_GATEWAY.md) serves OpenAI's Chat Completions API at
`https://<your-server>/v1/chat/completions`. This page says what that means in practice. The general rules
(keys, aliases, limits, priorities) are in [MODEL_GATEWAY.md](MODEL_GATEWAY.md); what has been run against a
real server is in [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md).

## How it works

The gateway does not implement the protocol itself. It checks the key, replaces the alias in `model` with the
model server's own name, applies the alias's defaults, and forwards the request to the model server: vLLM on GPU
installations, the llama.cpp server on CPU installations. So a field works when that model server supports it
for the model it serves. The gateway does not translate fields or emulate missing ones.

What the gateway itself changes:

| Field | What happens |
| --- | --- |
| `model` | Required. An alias such as `virelo-coder` (`GET /v1/models` lists the ones your key may use). It is sent upstream as the served model's name, and replies show the alias again. |
| `reasoning_effort` | Set from the alias's default when the request has none (`virelo-coder`: `medium`, `virelo-coder-fast`: `low`, `virelo-reasoner`: `high`). |
| other alias defaults | Set only when the request does not set them. |
| `stream_options.include_usage` | Always turned on upstream, so the gateway can count tokens. The final usage chunk is passed to you only if you asked for it. |

Everything else is passed through unchanged.

## Endpoints

| Method and path | Notes |
| --- | --- |
| `POST /v1/chat/completions` | Chat models only (`virelo-general`, `virelo-coder`, `virelo-coder-fast`, `virelo-reasoner`). Another alias answers `400 model_not_supported`. |
| `GET /v1/models`, `GET /v1/models/{id}` | OpenAI's list format, plus a `virelo` object per model: kind, availability, context length, protocols, licence. |
| `POST /v1/completions` | The legacy Completions API, on the chat model or the autocomplete model. |

## What is verified

From `backend/tests/e2e/test_gateway.py` against the GPU installation (vLLM, gpt-oss-20b), see
[CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#protocol-conformance):

- plain requests;
- streaming, with the usage chunk hidden unless `stream_options.include_usage` is set;
- tool calls (function calling) with `tool_choice: required`;
- the alias default for `reasoning_effort`.

Seven coding tools that use this API (OpenCode, Kilo Code, Continue, Cline, Qwen Code, Aider, OpenHands) and Roo
Code passed a small multi-step task through it ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)).

On CPU installations the llama.cpp server was only checked to answer this endpoint. Tool calls on CPU have not
been tested against the gateway.

## Not supported, or not verified

- **Fields the model server does not accept** fail with the model server's error. The gateway does not drop them.
- **Images and audio in messages**: the default chat model (gpt-oss-20b) is text only. Images work with
  Gemma 4 configured for image input ([models.md](models.md#alternative-gemma-4-26b-a4b)): `image_url` parts
  with a data URL were tested, one image per request, 16k context. Audio is not supported.
- **`n` greater than 1, `logprobs`, `response_format` with a JSON schema** and similar fields: passed through,
  but not tested here. Whether they work depends on vLLM or llama.cpp.
- **OpenAI's hosted features** (web search, file search and the like) are not part of Chat Completions, and
  Virelo does not run them.

## Errors

Errors use OpenAI's shape: `{"error": {"message", "type", "param", "code"}}`. Status codes are listed in
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#errors): 401 (key), 403 (endpoint not allowed for the key), 404
(`model_not_found`), 413 (body too large), 429 (limits, with `Retry-After`), 503 (`busy` or
`model_unavailable`, with `Retry-After`). An error from the model server itself is passed on with its status.

## Examples

`vk_...` stands for your own **Models only** key. Do not paste a real key into shared files.

```sh
curl -s https://<your-server>/v1/chat/completions \
  -H "Authorization: Bearer vk_..." -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "messages": [{"role": "user", "content": "Write a haiku about git."}]}'
```

Streaming, with the final usage chunk:

```sh
curl -sN https://<your-server>/v1/chat/completions \
  -H "Authorization: Bearer vk_..." -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "stream": true, "stream_options": {"include_usage": true},
       "messages": [{"role": "user", "content": "Count to five."}]}'
```

A tool call:

```sh
curl -s https://<your-server>/v1/chat/completions \
  -H "Authorization: Bearer vk_..." -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "tool_choice": "required",
       "messages": [{"role": "user", "content": "What is the weather in Oslo?"}],
       "tools": [{"type": "function", "function": {"name": "get_weather",
         "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]}'
```

The reply's `choices[0].message.tool_calls` holds the call. Send the result back as a `tool` message with the
call's `tool_call_id`.

With the OpenAI Python SDK:

```python
from openai import OpenAI

client = OpenAI(base_url="https://<your-server>/v1", api_key="vk_...")
reply = client.chat.completions.create(model="virelo-coder", messages=[{"role": "user", "content": "Hi"}])
print(reply.choices[0].message.content)
```
