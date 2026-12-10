# VS Code extension

The Virelo extension adds inline code completion to VS Code, and to editors built on it such as VSCodium. As you
type, suggestions from your own server's autocomplete model appear in grey, and Tab accepts them. Requests go
only to your Virelo server, and the extension has no telemetry.

The server needs its autocomplete model ([FIM_AUTOCOMPLETE.md](FIM_AUTOCOMPLETE.md)).

## Install

Each release has `virelo-<version>.vsix` attached, and its checksum is in the release's signed `SHA256SUMS`.

```sh
code --install-extension virelo-0.3.0.vsix
```

You can also use **Extensions → … → Install from VSIX**. To build it from a checkout instead:
`cd extensions/vscode && npm ci && npm run package`.

## Connect

1. In Virelo, open **Settings → API keys** and create a key with access **Models only**. You can limit it to
   `virelo-autocomplete` and the `fim` endpoint.
2. In VS Code, run **Virelo: Connect to a Virelo server** from the command palette. Enter the server's
   address, then the key. The extension checks both against the server, then stores the key in VS Code's secret
   storage (the operating system's keychain).

In dev containers and on remote machines, the extension also reads `VIRELO_BASE_URL` and
`VIRELO_INFERENCE_KEY` from the environment VS Code starts with.

## Using it

- **Where it suggests**: on an empty line it suggests up to `virelo.autocomplete.maxLines` lines (8 by
  default). In the middle of a line it completes that line. It does not suggest inside a word, or when other code
  follows the cursor. Closing brackets, quotes and punctuation after the cursor are fine.
- **Context**: up to four other open files of the same language are sent with each request, so the model knows
  names defined there.
- **Requests**: they start after a 150 ms pause in typing. Typing on cancels the request, and the server stops
  generating.
- **The status bar item** shows the state:

  | Icon | State |
  | --- | --- |
  | sparkle | on |
  | spinning | asking |
  | clock | the server is busy, or a limit was reached; it waits for the server's `Retry-After` |
  | warning | the key was refused, or autocomplete is unavailable |
  | plug | not connected |

  Clicking it opens a menu to turn autocomplete off, reconnect, or open the settings.

| Setting | Default | |
| --- | --- | --- |
| `virelo.serverUrl` | | set by Connect |
| `virelo.autocomplete.enabled` | `true` | |
| `virelo.autocomplete.model` | `virelo-autocomplete` | model alias |
| `virelo.autocomplete.debounceMs` | `150` | |
| `virelo.autocomplete.maxLines` | `8` | on an empty line |
| `virelo.autocomplete.disabledLanguages` | `plaintext`, `markdown`, `scminput` | |
| `virelo.autocomplete.contextFiles` | `4` | other open files sent as context |

Requests count toward your daily allowance and the key's limits, like every gateway request. The request log
records them with the client `virelo-vscode/<version>`.

## How it was tested

- **Unit tests** (`npm test`, 9 tests) cover:
  - when to suggest, and single-line versus multi-line;
  - clipping, the choice of context files, and cleaning the answer;
  - the cache;
  - the HTTP outcomes for 200, 401, 503 with `Retry-After`, 404 and cancellation.
- **In VS Code**: `npm run test:integration` starts the real VS Code, through `@vscode/test-electron` and a
  virtual display, against a live server. The Dockerfile in `test/integration/` gives a headless environment for
  it. On the reference server, with Qwen2.5-Coder-1.5B, it accepted two suggestions with the inline-suggestion
  commit command, which is what Tab runs:
  - the body of `fibonacci` on an empty line (the recursive version, six lines);
  - `from geometry import circle_area`, a name defined only in another open file.
