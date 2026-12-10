// SPDX-License-Identifier: AGPL-3.0-or-later
// Virelo for VS Code: inline code completion from a self-hosted Virelo server (docs/VS_CODE_EXTENSION.md).
// The key is kept in VS Code's secret storage (the OS keychain); nothing is sent anywhere but that server.

import * as vscode from "vscode";
import { complete, listModels, normaliseUrl, setVersion } from "./client.ts";
import {
  type ContextFile,
  type Position,
  buildRequest,
  CompletionCache,
  cleanCompletion,
  shouldComplete,
} from "./completion.ts";

const SECRET = "virelo.key";
type State = "off" | "ready" | "working" | "busy" | "refused" | "unavailable" | "disconnected";

let status: vscode.StatusBarItem;
let state: State = "disconnected";
let detail = "";
let pausedUntil = 0;
const cache = new CompletionCache();

function cfg() {
  return vscode.workspace.getConfiguration("virelo");
}

function setState(s: State, message = ""): void {
  state = s;
  detail = message;
  const icon = {
    off: "$(circle-slash)",
    ready: "$(sparkle)",
    working: "$(sync~spin)",
    busy: "$(watch)",
    refused: "$(warning)",
    unavailable: "$(warning)",
    disconnected: "$(plug)",
  }[s];
  status.text = `${icon} Virelo`;
  status.tooltip = {
    off: "Virelo autocomplete is off",
    ready: "Virelo autocomplete is on",
    working: "Virelo is completing…",
    busy: `The server is busy or a limit was reached: ${message}`,
    refused: `The server refused the key: ${message}. Run "Virelo: Connect" again.`,
    unavailable: `Autocomplete is unavailable: ${message}`,
    disconnected: 'Not connected: run "Virelo: Connect to a Virelo server"',
  }[s];
}

async function connect(context: vscode.ExtensionContext): Promise<void> {
  const current = cfg().get<string>("serverUrl") || "";
  const raw = await vscode.window.showInputBox({
    title: "Virelo server",
    prompt: "The address of your Virelo server",
    value: current,
    placeHolder: "https://virelo.example.org",
    ignoreFocusOut: true,
  });
  if (!raw) return;
  let url: string;
  try {
    url = normaliseUrl(raw);
  } catch (e) {
    void vscode.window.showErrorMessage((e as Error).message);
    return;
  }
  const open = "Open API keys";
  void vscode.window
    .showInformationMessage('Create a "Models only" key in Virelo under Settings → API keys.', open)
    .then((choice) => {
      if (choice === open) void vscode.env.openExternal(vscode.Uri.parse(`${url}/settings#api-keys`));
    });
  const key = await vscode.window.showInputBox({
    title: "Virelo key",
    prompt: "Paste the key (vk_…)",
    password: true,
    ignoreFocusOut: true,
    validateInput: (v) => (v.trim().startsWith("vk_") ? null : "Keys start with vk_"),
  });
  if (!key) return;
  try {
    const models = await listModels(url, key.trim());
    await context.secrets.store(SECRET, key.trim());
    await cfg().update("serverUrl", url, vscode.ConfigurationTarget.Global);
    cache.clear();
    pausedUntil = 0;
    const model = cfg().get<string>("autocomplete.model") || "virelo-autocomplete";
    setState(cfg().get<boolean>("autocomplete.enabled") ? "ready" : "off");
    const note = models.includes(model) ? "" : ` (${model} is not available yet: the server has no autocomplete model)`;
    void vscode.window.showInformationMessage(`Connected to ${url}${note}.`);
  } catch (e) {
    void vscode.window.showErrorMessage(`Not connected: ${(e as Error).message}`);
  }
}

/** The server and key: from "Virelo: Connect", or VIRELO_BASE_URL / VIRELO_INFERENCE_KEY in the environment
 * VS Code was started with (dev containers, remote machines, automated tests). */
async function connection(context: vscode.ExtensionContext): Promise<{ url?: string; key?: string }> {
  let url = cfg().get<string>("serverUrl") || process.env.VIRELO_BASE_URL || "";
  try {
    url = url ? normaliseUrl(url) : "";
  } catch {
    url = "";
  }
  const key = (await context.secrets.get(SECRET)) || process.env.VIRELO_INFERENCE_KEY || "";
  return { url: url || undefined, key: key || undefined };
}

class Provider implements vscode.InlineCompletionItemProvider {
  private readonly context: vscode.ExtensionContext;
  constructor(context: vscode.ExtensionContext) {
    this.context = context;
  }

  async provideInlineCompletionItems(
    document: vscode.TextDocument,
    position: vscode.Position,
    _ctx: vscode.InlineCompletionContext,
    token: vscode.CancellationToken,
  ): Promise<vscode.InlineCompletionItem[] | undefined> {
    const c = cfg();
    if (!c.get<boolean>("autocomplete.enabled")) return;
    if ((c.get<string[]>("autocomplete.disabledLanguages") ?? []).includes(document.languageId)) return;
    if (Date.now() < pausedUntil) return;
    const { url, key } = await connection(this.context);
    if (!url || !key) {
      setState("disconnected");
      return;
    }
    const p: Position = {
      text: document.getText(),
      offset: document.offsetAt(position),
      path: vscode.workspace.asRelativePath(document.uri, false),
      languageId: document.languageId,
    };
    if (!shouldComplete(p)) return;
    const others: ContextFile[] = vscode.workspace.textDocuments
      .filter((d) => d.uri.scheme === "file" && d !== document)
      .map((d) => ({ path: vscode.workspace.asRelativePath(d.uri, false), text: d.getText(), languageId: d.languageId }));
    const req = buildRequest(p, others, {
      model: c.get<string>("autocomplete.model") || "virelo-autocomplete",
      maxLines: c.get<number>("autocomplete.maxLines") ?? 8,
      contextFiles: c.get<number>("autocomplete.contextFiles") ?? 4,
    });
    const k = CompletionCache.key(req);
    let text = cache.get(k);
    if (text === undefined) {
      const debounce = c.get<number>("autocomplete.debounceMs") ?? 150;
      if (debounce > 0) await new Promise((r) => setTimeout(r, debounce));
      if (token.isCancellationRequested) return;
      const abort = new AbortController();
      const sub = token.onCancellationRequested(() => abort.abort());
      setState("working");
      try {
        const out = await complete(url, key, req, abort.signal);
        switch (out.kind) {
          case "ok":
            text = cleanCompletion(out.completion, p, req.max_lines);
            cache.set(k, text);
            setState("ready");
            break;
          case "cancelled":
            setState("ready");
            return;
          case "busy":
            pausedUntil = Date.now() + out.retryAfterMs;
            setState("busy", out.message);
            return;
          case "refused":
            pausedUntil = Date.now() + 60_000;
            setState("refused", out.message);
            return;
          case "unavailable":
            pausedUntil = Date.now() + 10_000;
            setState("unavailable", out.message);
            return;
        }
      } finally {
        sub.dispose();
      }
    }
    if (!text || token.isCancellationRequested) return;
    return [new vscode.InlineCompletionItem(text, new vscode.Range(position, position))];
  }
}

async function menu(context: vscode.ExtensionContext): Promise<void> {
  const enabled = cfg().get<boolean>("autocomplete.enabled");
  const items: (vscode.QuickPickItem & { run: () => unknown })[] = [
    {
      label: enabled ? "$(circle-slash) Turn autocomplete off" : "$(sparkle) Turn autocomplete on",
      run: () => vscode.commands.executeCommand("virelo.toggleAutocomplete"),
    },
    { label: "$(plug) Connect to a Virelo server…", run: () => connect(context) },
    {
      label: "$(gear) Settings",
      run: () => vscode.commands.executeCommand("workbench.action.openSettings", "virelo"),
    },
  ];
  const pick = await vscode.window.showQuickPick(items, { title: `Virelo${detail ? `: ${detail}` : ""}` });
  await pick?.run();
}

export async function activate(context: vscode.ExtensionContext): Promise<{ state: () => State }> {
  setVersion(String(context.extension.packageJSON.version ?? ""));
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  status.command = "virelo.menu";
  status.show();
  const conn = await connection(context);
  const connected = Boolean(conn.url && conn.key);
  setState(!connected ? "disconnected" : cfg().get<boolean>("autocomplete.enabled") ? "ready" : "off");
  context.subscriptions.push(
    status,
    vscode.languages.registerInlineCompletionItemProvider({ pattern: "**" }, new Provider(context)),
    vscode.commands.registerCommand("virelo.connect", () => connect(context)),
    vscode.commands.registerCommand("virelo.disconnect", async () => {
      await context.secrets.delete(SECRET);
      cache.clear();
      setState("disconnected");
    }),
    vscode.commands.registerCommand("virelo.toggleAutocomplete", async () => {
      const on = !cfg().get<boolean>("autocomplete.enabled");
      await cfg().update("autocomplete.enabled", on, vscode.ConfigurationTarget.Global);
      pausedUntil = 0;
      setState(on ? "ready" : "off");
    }),
    vscode.commands.registerCommand("virelo.menu", () => menu(context)),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("virelo")) cache.clear();
    }),
  );
  return { state: () => state };
}

export function deactivate(): void {}
