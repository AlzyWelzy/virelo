# Virelo for VS Code

Inline code completion from your own self-hosted [Virelo](https://github.com/AlzyWelzy/virelo) server. The
suggestions come from the autocomplete model on that server; nothing is sent anywhere else, and the extension
collects no telemetry.

1. In Virelo, create a **Models only** key under Settings → API keys.
2. Run **Virelo: Connect to a Virelo server** and give the server's address and the key. The key is kept in
   VS Code's secret storage.
3. Type. Suggestions appear in grey; Tab accepts.

The status bar item shows the state (on, off, busy, key refused) and opens a menu. Settings are under
`virelo.*`. The server needs its autocomplete model installed (`sudo ./install.sh --autocomplete`). See
[docs/VS_CODE_EXTENSION.md](https://github.com/AlzyWelzy/virelo/blob/main/docs/VS_CODE_EXTENSION.md).

Licence: AGPL-3.0-or-later.
