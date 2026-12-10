# MCP integration

Virelo touches the [Model Context Protocol](https://modelcontextprotocol.io) (MCP) in two places:

| | What it is | Where |
| --- | --- | --- |
| Virelo as an MCP server | `https://<your-server>/api/mcp`: an MCP client (an assistant or agent) can search your knowledge base, read your files, ask Virelo's assistant and run jobs | below; full reference in [SDK.md](SDK.md#mcp-server) |
| MCP servers inside `virelo acp` | the local ACP agent starts the stdio MCP servers your editor passes and offers their tools to the model | [ACP_INTEGRATION.md](ACP_INTEGRATION.md#what-the-agent-can-do) |

The model gateway itself does not run MCP servers. A Responses API request with a remote MCP tool (`type: mcp`)
has that tool removed ([OPENAI_RESPONSES_COMPATIBILITY.md](OPENAI_RESPONSES_COMPATIBILITY.md)).

## Virelo's MCP server

- **Transport**: Streamable HTTP, built on the official `mcp` Python SDK. Stdio and the older SSE transport are
  not offered.
- **Key**: a **Full API** key (`Authorization: Bearer vk_...`). A **Models only** key is refused, because it
  may only use the model gateway. Browser session cookies are not accepted.
- **Acts as the key's user**: the same workspace roles, quotas and row-level security as the REST API.
- **Rate limit**: 240 MCP requests per minute per user, on top of the API's own limits.
- **Stateless**: no sticky sessions are needed.

### Tools

`list_workspaces`, `search_knowledge`, `list_assets`, `get_asset_text`, `chat`, `list_job_kinds`, `submit_job`
and `job_status`. Their arguments and results are listed in [SDK.md](SDK.md#tools). Without `workspace_id`, a
tool uses the user's first workspace. API errors come back as MCP tool errors with the same message.

The MCP server offers tools only. It has no MCP resources or prompts, and no tools for coding projects or
sessions; use the [command line or API](PERSISTENT_SESSIONS.md) for those.

### Connecting a client

Claude Code (`vk_...` is a placeholder for your own Full API key):

```sh
claude mcp add --transport http virelo https://<your-server>/api/mcp \
  --header "Authorization: Bearer vk_..."
```

Clients that read an `.mcp.json`-style file:

```json
{
  "mcpServers": {
    "virelo": {
      "type": "http",
      "url": "https://<your-server>/api/mcp",
      "headers": { "Authorization": "Bearer vk_..." }
    }
  }
}
```

Any client that supports Streamable HTTP with a custom `Authorization` header should work. Only Claude Code's
command above is documented here; other MCP clients have not been tested against Virelo.

### Checking it

```sh
curl -s https://<your-server>/api/mcp \
  -H "Authorization: Bearer $VIRELO_API_KEY" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

Without a key the answer is `401` before the MCP layer sees the request.

### Turning it off

There is nothing to configure. To disable it for everyone, block `/api/mcp` in your reverse proxy. To stop one
person using it, revoke their API keys.

## MCP servers in `virelo acp`

- **Local** (`virelo acp`): stdio MCP servers that the editor passes in a new session are started on your
  computer and their tools offered to the model. Each call asks for permission first. HTTP and SSE MCP servers
  are not supported, and the agent says so in its capabilities.
- **Remote** (`virelo acp --remote`): the editor's MCP servers are not used, because the agent runs on the
  server. The agent says so in its first answer.

## How it was tested

- `backend/tests/unit/test_devplatform_mcp.py`: the tool list, refusals without a key or with an unknown key,
  the rate limit, API errors turned into tool errors, and a full tool call acting as the key's user.
- `sdk/python/tests/test_acp.py`: stdio MCP tools in the local ACP agent.
- `sdk/python/tests/test_acp_remote.py`: MCP servers declined by the remote agent.
