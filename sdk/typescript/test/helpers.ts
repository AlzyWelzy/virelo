// SPDX-License-Identifier: AGPL-3.0-or-later
// A scripted fake of the Virelo API for unit tests: routes match "METHOD /path" (query ignored).

import { Virelo } from "../src/index.ts";

export interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

type Handler = (call: Call, n: number) => Response | Promise<Response>;

export function json(data: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

export function sse(events: { id?: string; data: unknown }[], chunkSize = 7): Response {
  const text = events.map((e) => `${e.id ? `id: ${e.id}\n` : ""}data: ${JSON.stringify(e.data)}\n\n`).join(": keep-alive\n\n");
  const bytes = new TextEncoder().encode(text);
  // Split into small chunks so the parser sees lines broken across reads.
  const stream = new ReadableStream<Uint8Array>({
    start(ctl) {
      for (let i = 0; i < bytes.length; i += chunkSize) ctl.enqueue(bytes.slice(i, i + chunkSize));
      ctl.close();
    },
  });
  return new Response(stream, { headers: { "content-type": "text/event-stream" } });
}

export const RUN = {
  id: "r1",
  conversation_id: "c1",
  status: "running",
  model: "m",
  usage: null,
  error: null,
  created_at: "2026-01-01T00:00:00Z",
  started_at: null,
  finished_at: null,
};

export class FakeAPI {
  readonly calls: Call[] = [];
  private routes = new Map<string, Handler>();
  private counts = new Map<string, number>();

  on(route: string, handler: Handler): this;
  on(route: string, data: unknown): this;
  on(route: string, handler: unknown): this {
    this.routes.set(route, typeof handler === "function" ? (handler as Handler) : () => json(handler));
    return this;
  }

  fetch = async (input: string, init: RequestInit): Promise<Response> => {
    const u = new URL(input);
    const method = (init.method ?? "GET").toUpperCase();
    let body: unknown = init.body ?? null;
    if (typeof body === "string") body = JSON.parse(body);
    const call: Call = { method, path: u.pathname, query: u.searchParams, headers: new Headers(init.headers), body };
    this.calls.push(call);
    const key = `${method} ${u.pathname}`;
    const h = this.routes.get(key);
    if (!h) return json({ detail: `no route ${key}` }, 599);
    const n = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, n);
    return h(call, n);
  };

  client(opts: { workspaceId?: string; maxRetries?: number } = {}): Virelo {
    const v = new Virelo({ baseUrl: "https://virelo.test/api/", apiKey: "vk_test", fetch: this.fetch, ...opts });
    v.sleep = async () => undefined;
    return v;
  }
}
