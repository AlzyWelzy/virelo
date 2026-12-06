// SPDX-License-Identifier: AGPL-3.0-or-later
// HTTP calls to the Virelo model gateway. Uses the runtime's fetch (Node 18+, which VS Code ships).

import type { CompletionRequest } from "./completion.ts";

// The gateway's request log names the client from this; the extension sets its version at start.
export let USER_AGENT = "virelo-vscode";
export function setVersion(version: string): void {
  USER_AGENT = `virelo-vscode/${version}`;
}

export type Outcome =
  | { kind: "ok"; completion: string }
  | { kind: "refused"; message: string } // 401/403: the key is wrong, revoked, or may not use this
  | { kind: "busy"; retryAfterMs: number; message: string } // 429/503: limits or the model is busy
  | { kind: "unavailable"; message: string } // 404 alias unknown, 5xx, network
  | { kind: "cancelled" };

export function normaliseUrl(url: string): string {
  let u = url.trim().replace(/\/+$/, "");
  if (u.endsWith("/api")) u = u.slice(0, -4);
  if (u.endsWith("/v1")) u = u.slice(0, -3);
  if (!/^https?:\/\/[^/\s]+/.test(u)) throw new Error("The server URL must start with https:// (or http://)");
  return u;
}

async function errorMessage(r: Response): Promise<string> {
  try {
    const body = (await r.json()) as { error?: { message?: string }; detail?: string };
    return body.error?.message || body.detail || `HTTP ${r.status}`;
  } catch {
    return `HTTP ${r.status}`;
  }
}

export async function complete(
  baseUrl: string,
  key: string,
  body: CompletionRequest,
  signal: AbortSignal,
  fetchImpl: typeof fetch = fetch,
): Promise<Outcome> {
  let r: Response;
  try {
    r = await fetchImpl(`${baseUrl}/v1/ide/completions`, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${key}`, "user-agent": USER_AGENT },
      body: JSON.stringify(body),
      signal,
    });
  } catch (e) {
    if (signal.aborted) return { kind: "cancelled" };
    return { kind: "unavailable", message: `Could not reach ${baseUrl}: ${(e as Error).message}` };
  }
  if (r.ok) {
    const data = (await r.json()) as { completion?: string };
    return { kind: "ok", completion: typeof data.completion === "string" ? data.completion : "" };
  }
  const message = await errorMessage(r);
  if (r.status === 401 || r.status === 403) return { kind: "refused", message };
  if (r.status === 429 || r.status === 503) {
    const ra = Number(r.headers.get("retry-after"));
    return { kind: "busy", retryAfterMs: Number.isFinite(ra) && ra > 0 ? ra * 1000 : 5000, message };
  }
  return { kind: "unavailable", message };
}

/** The model aliases the key may use (GET /v1/models): a check that the URL and key work. */
export async function listModels(baseUrl: string, key: string, fetchImpl: typeof fetch = fetch): Promise<string[]> {
  const r = await fetchImpl(`${baseUrl}/v1/models`, { headers: { authorization: `Bearer ${key}` } });
  if (r.status === 401) throw new Error("The server refused the key (revoked, expired or mistyped).");
  if (!r.ok) throw new Error(`The server answered ${r.status}: ${await errorMessage(r)}`);
  const data = (await r.json()) as { data?: { id: string }[] };
  return (data.data ?? []).map((m) => m.id);
}
