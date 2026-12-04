// SPDX-License-Identifier: AGPL-3.0-or-later
// Fetch-based client for the Virelo API. No runtime dependencies: runs on Node 20+, Deno, Bun and browsers.

import { APIConnectionError, APIError, VireloError, errorFromBody } from "./errors.ts";
import { readSSE } from "./sse.ts";
import type {
  Asset,
  ChatResult,
  Chunk,
  Collection,
  Conversation,
  ConversationDetail,
  EventType,
  Job,
  JobKind,
  KnowledgeDocument,
  Me,
  Message,
  Run,
  RunEvent,
  SearchHit,
  Upload,
  VireloEvent,
  Webhook,
  WebhookDelivery,
  Workspace,
} from "./types.ts";

export const VERSION = "0.1.0";
/** Files larger than this use the resumable chunked upload. */
export const DIRECT_UPLOAD_MAX = 64 * 1024 * 1024;

const IDEMPOTENT = new Set(["GET", "HEAD", "PUT", "DELETE", "OPTIONS"]);
const RETRY_STATUSES = new Set([429, 502, 503, 504]);
const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);

type FetchLike = (input: string, init: RequestInit) => Promise<Response>;
type Query = Record<string, string | number | boolean | null | undefined>;

export interface ClientOptions {
  /** Server URL, e.g. https://virelo.example.com. Defaults to $VIRELO_BASE_URL. A trailing /api is accepted. */
  baseUrl?: string;
  /** An API key (vk_...). Defaults to $VIRELO_API_KEY. */
  apiKey?: string;
  /** Workspace used when a method's workspaceId is omitted. Defaults to $VIRELO_WORKSPACE, then your first workspace. */
  workspaceId?: string;
  /** Per-request timeout in milliseconds (default 60000). Streaming and uploads use their own longer limits. */
  timeoutMs?: number;
  /** Retries for 429, 502-504 and network failures (default 2). Only requests safe to repeat are retried after reaching the server. */
  maxRetries?: number;
  /** A custom fetch (testing, proxies). Defaults to globalThis.fetch. */
  fetch?: FetchLike;
}

export interface RequestOptions {
  query?: Query;
  json?: unknown;
  body?: BodyInit;
  headers?: Record<string, string>;
  timeoutMs?: number;
  signal?: AbortSignal;
}

/** Anything the uploader accepts. In Node, `await fs.openAsBlob(path)` gives a Blob without reading the file. */
export type FileInput = Blob | ArrayBuffer | ArrayBufferView;

function env(name: string): string | undefined {
  const p = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process;
  const v = p?.env?.[name];
  return v ? v : undefined;
}

function normaliseBaseUrl(url: string): string {
  let u = url.trim().replace(/\/+$/, "");
  if (u.endsWith("/api")) u = u.slice(0, -4);
  if (!/^https?:\/\//i.test(u)) throw new VireloError(`The base URL must start with http:// or https:// (got "${url}")`);
  return u;
}

function id(value: string | { id: string }): string {
  const v = typeof value === "string" ? value : value.id;
  return encodeURIComponent(v);
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason);
    const t = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(t);
        reject(signal.reason);
      },
      { once: true },
    );
  });
}

export function backoffMs(attempt: number, retryAfter?: string | null, capMs = 20_000): number {
  if (retryAfter) {
    const s = Number(retryAfter);
    if (Number.isFinite(s)) return Math.min(Math.max(s * 1000, 0), capMs);
  }
  return Math.min(capMs, 500 * 2 ** attempt) * (0.5 + Math.random() / 2);
}

function toBlob(file: FileInput, type?: string): Blob {
  if (file instanceof Blob) return file;
  const opts = type ? { type } : undefined;
  if (file instanceof ArrayBuffer) return new Blob([file], opts);
  const view = new Uint8Array(file.buffer as ArrayBuffer, file.byteOffset, file.byteLength);
  return new Blob([view], opts);
}

function isTimeout(e: unknown): boolean {
  return e instanceof Error && (e.name === "TimeoutError" || e.name === "AbortError");
}

/**
 * The Virelo API client.
 *
 * ```ts
 * const v = new Virelo({ baseUrl: "https://virelo.example.com", apiKey: process.env.VIRELO_API_KEY });
 * const answer = await v.chat.ask("Summarise our onboarding guide");
 * ```
 */
export class Virelo {
  readonly baseUrl: string;
  readonly maxRetries: number;
  readonly timeoutMs: number;
  /** @internal */ sleep: (ms: number, signal?: AbortSignal) => Promise<void> = sleep;
  private readonly apiKey: string | undefined;
  private readonly fetchImpl: FetchLike;
  private defaultWs: string | undefined;

  readonly workspaces = new Workspaces(this);
  readonly conversations = new Conversations(this);
  readonly runs = new Runs(this);
  readonly chat = new Chat(this);
  readonly assets = new Assets(this);
  readonly jobs = new Jobs(this);
  readonly knowledge = new Knowledge(this);
  readonly webhooks = new Webhooks(this);
  readonly events = new Events(this);

  constructor(opts: ClientOptions = {}) {
    const base = opts.baseUrl ?? env("VIRELO_BASE_URL");
    if (!base) throw new VireloError("No server URL: pass baseUrl or set VIRELO_BASE_URL");
    this.baseUrl = normaliseBaseUrl(base);
    this.apiKey = opts.apiKey ?? env("VIRELO_API_KEY");
    this.defaultWs = opts.workspaceId ?? env("VIRELO_WORKSPACE");
    this.timeoutMs = opts.timeoutMs ?? 60_000;
    this.maxRetries = Math.max(0, opts.maxRetries ?? 2);
    const f = opts.fetch ?? (globalThis.fetch as FetchLike | undefined);
    if (!f) throw new VireloError("No fetch implementation available: pass one in the options");
    this.fetchImpl = opts.fetch ? f : (input, init) => globalThis.fetch(input, init);
  }

  // ------------------------------------------------------------------ plumbing

  private url(path: string, query?: Query): string {
    let u = this.baseUrl + path;
    if (query) {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
      const s = q.toString();
      if (s) u += `?${s}`;
    }
    return u;
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    const h: Record<string, string> = { Accept: "application/json" };
    if (typeof (globalThis as { window?: unknown }).window === "undefined") h["User-Agent"] = `virelo-js/${VERSION}`;
    if (this.apiKey) h.Authorization = `Bearer ${this.apiKey}`;
    return { ...h, ...extra };
  }

  /** Send a request with retries. Resolves with the Response for 2xx/3xx; throws APIError otherwise. */
  async request(method: string, path: string, opts: RequestOptions = {}): Promise<Response> {
    method = method.toUpperCase();
    const headers = this.headers(opts.headers);
    let body = opts.body;
    if (opts.json !== undefined) {
      body = JSON.stringify(opts.json);
      headers["Content-Type"] = "application/json";
    }
    const url = this.url(path, opts.query);
    for (let attempt = 0; ; attempt++) {
      const last = attempt >= this.maxRetries;
      const signals = [AbortSignal.timeout(opts.timeoutMs ?? this.timeoutMs)];
      if (opts.signal) signals.push(opts.signal);
      let res: Response;
      try {
        res = await this.fetchImpl(url, { method, headers, body, redirect: "manual", signal: AbortSignal.any(signals) });
      } catch (e) {
        if (opts.signal?.aborted) throw e;
        // fetch does not say whether the request reached the server; only repeat requests safe to repeat.
        if (!last && IDEMPOTENT.has(method)) {
          await this.sleep(backoffMs(attempt), opts.signal);
          continue;
        }
        const why = isTimeout(e) ? "timed out" : e instanceof Error ? (e.cause instanceof Error ? e.cause.message : e.message) : String(e);
        throw new APIConnectionError(`Could not reach ${this.baseUrl}: ${why}`);
      }
      if (res.status < 400) return res;
      if (!last && (res.status === 429 || (RETRY_STATUSES.has(res.status) && IDEMPOTENT.has(method)))) {
        await res.body?.cancel().catch(() => undefined);
        await this.sleep(backoffMs(attempt, res.headers.get("retry-after")), opts.signal);
        continue;
      }
      const text = await res.text().catch(() => "");
      let parsed: unknown = text;
      try {
        parsed = text ? JSON.parse(text) : null;
      } catch {
        /* not JSON */
      }
      throw errorFromBody(res.status, parsed);
    }
  }

  /** Send a request and parse the JSON answer (undefined for an empty body). */
  async json<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
    const res = await this.request(method, path, opts);
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  /** Your account and the workspaces you belong to. */
  me(): Promise<Me> {
    return this.json("GET", "/api/auth/me");
  }

  /** Resolve the workspace to use: the argument, the client default, or your first workspace. */
  async workspaceId(workspaceId?: string | null): Promise<string> {
    if (workspaceId) return id(workspaceId);
    if (!this.defaultWs) {
      const ws = await this.workspaces.list();
      if (!ws.length) throw new VireloError("This account has no workspace.");
      this.defaultWs = ws[0]!.id;
    }
    return id(this.defaultWs);
  }
}

abstract class Resource {
  protected readonly c: Virelo;
  constructor(client: Virelo) {
    this.c = client;
  }
}

export class Workspaces extends Resource {
  list(): Promise<Workspace[]> {
    return this.c.json("GET", "/api/workspaces");
  }
  get(workspaceId: string): Promise<Workspace> {
    return this.c.json("GET", `/api/workspaces/${id(workspaceId)}`);
  }
  create(name: string): Promise<Workspace> {
    return this.c.json("POST", "/api/workspaces", { json: { name } });
  }
}

export class Conversations extends Resource {
  async list(opts: { workspaceId?: string; limit?: number } = {}): Promise<Conversation[]> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/conversations`, { query: { limit: opts.limit ?? 100 } });
  }
  async create(opts: { workspaceId?: string; title?: string } = {}): Promise<Conversation> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("POST", `/api/workspaces/${ws}/conversations`, { json: { title: opts.title ?? "New conversation" } });
  }
  get(conversationId: string): Promise<ConversationDetail> {
    return this.c.json("GET", `/api/conversations/${id(conversationId)}`);
  }
  rename(conversationId: string, title: string): Promise<Conversation> {
    return this.c.json("PATCH", `/api/conversations/${id(conversationId)}`, { json: { title } });
  }
  async delete(conversationId: string): Promise<void> {
    await this.c.json("DELETE", `/api/conversations/${id(conversationId)}`);
  }
}

export class Runs extends Resource {
  get(runId: string): Promise<Run> {
    return this.c.json("GET", `/api/runs/${id(runId)}`);
  }
  async cancel(runId: string): Promise<void> {
    await this.c.json("POST", `/api/runs/${id(runId)}/cancel`);
  }

  /**
   * Stream a run's events until the final `done` event. A dropped connection is resumed from the
   * last event received (Last-Event-ID), up to `reconnects` times in a row.
   */
  async *events(
    runId: string,
    opts: { lastEventId?: string; reconnects?: number; signal?: AbortSignal } = {},
  ): AsyncGenerator<RunEvent> {
    const rid = id(runId);
    const reconnects = opts.reconnects ?? 5;
    let last = opts.lastEventId;
    let failures = 0;
    for (;;) {
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      if (last) headers["Last-Event-ID"] = last;
      let res: Response;
      try {
        // A long timeout: the server sends keep-alive comments, so silence means a dead connection.
        res = await this.c.request("GET", `/api/runs/${rid}/events`, { headers, timeoutMs: 24 * 3600_000, signal: opts.signal });
      } catch (e) {
        if (!(e instanceof APIConnectionError) || ++failures > reconnects) throw e;
        await this.c.sleep(backoffMs(failures), opts.signal);
        continue;
      }
      if (!res.body) throw new APIConnectionError(`The event stream of run ${rid} has no body`);
      try {
        for await (const msg of readSSE(res.body)) {
          const ev = JSON.parse(msg.data) as RunEvent;
          if (msg.id) {
            ev.eventId = msg.id;
            last = msg.id;
          }
          failures = 0;
          yield ev;
          if (ev.type === "done") return;
        }
      } catch (e) {
        if (opts.signal?.aborted || e instanceof SyntaxError) throw e;
        if (++failures > reconnects) throw new APIConnectionError(`Lost the event stream of run ${rid}: ${String(e)}`);
        await this.c.sleep(backoffMs(failures), opts.signal);
        continue;
      }
      // The stream closed without `done`: ask again (the server always ends with `done`).
      if (++failures > reconnects) return;
    }
  }

  /** Poll until the run finishes. Rejects after `timeoutMs` (default 10 minutes). */
  async wait(runId: string, opts: { timeoutMs?: number; pollMs?: number; signal?: AbortSignal } = {}): Promise<Run> {
    const deadline = Date.now() + (opts.timeoutMs ?? 600_000);
    for (;;) {
      const run = await this.get(runId);
      if (TERMINAL.has(run.status)) return run;
      if (Date.now() > deadline) throw new VireloError(`Run ${runId} is still ${run.status} after the timeout`);
      await this.c.sleep(opts.pollMs ?? 1000, opts.signal);
    }
  }
}

/** A chat turn in progress. Iterate it for events; `text` accumulates the answer and `run` is final after `done`. */
export class ChatStream implements AsyncIterable<RunEvent> {
  readonly conversationId: string;
  readonly message: Message;
  run: Run;
  text = "";
  readonly events: RunEvent[] = [];
  private readonly c: Virelo;
  private readonly signal: AbortSignal | undefined;

  constructor(client: Virelo, conversationId: string, message: Message, run: Run, signal?: AbortSignal) {
    this.c = client;
    this.conversationId = conversationId;
    this.message = message;
    this.run = run;
    this.signal = signal;
  }

  async *[Symbol.asyncIterator](): AsyncGenerator<RunEvent> {
    for await (const ev of this.c.runs.events(this.run.id, { signal: this.signal })) {
      this.events.push(ev);
      if (ev.type === "text") this.text += ev.delta;
      else if (ev.type === "done") this.run = ev.run;
      yield ev;
    }
  }

  /** Consume the rest of the stream. */
  async done(): Promise<this> {
    for await (const _ of this) {
      /* drain */
    }
    return this;
  }
}

export class Chat extends Resource {
  /** Send a message; returns your stored message and the started run (follow it with runs.events). */
  async send(conversationId: string, content: string): Promise<{ message: Message; run: Run }> {
    return this.c.json("POST", `/api/conversations/${id(conversationId)}/messages`, { json: { content } });
  }

  /** Send a message (in a new conversation unless one is given) and return a live event stream. */
  async stream(
    content: string,
    opts: { conversationId?: string; workspaceId?: string; title?: string; signal?: AbortSignal } = {},
  ): Promise<ChatStream> {
    let conversationId = opts.conversationId;
    if (!conversationId) {
      const title = opts.title ?? content.split(/\s+/).filter(Boolean).join(" ").slice(0, 80);
      conversationId = (await this.c.conversations.create({ workspaceId: opts.workspaceId, title })).id;
    }
    const { message, run } = await this.send(conversationId, content);
    return new ChatStream(this.c, conversationId, message, run, opts.signal);
  }

  /** Send a message and wait for the complete answer. */
  async ask(content: string, opts: { conversationId?: string; workspaceId?: string; signal?: AbortSignal } = {}): Promise<ChatResult> {
    const s = await (await this.stream(content, opts)).done();
    const run = TERMINAL.has(s.run.status) ? s.run : await this.c.runs.wait(s.run.id, { signal: opts.signal });
    let answer = s.text;
    if (run.status === "succeeded") {
      const conv = await this.c.conversations.get(s.conversationId);
      const saved = conv.messages.filter((m) => m.run_id === run.id && m.role === "assistant");
      if (saved.length) answer = saved[saved.length - 1]!.content;
    }
    return { conversation_id: s.conversationId, run, answer, events: s.events };
  }
}

export interface UploadOptions {
  workspaceId?: string;
  /** File name. Required unless the input is a File with a name. */
  name?: string;
  mime?: string;
  /** Force (true) or forbid (false) the chunked upload. By default only files over 64 MB are chunked. */
  chunked?: boolean;
  /** Called after each part with the bytes sent so far. */
  onProgress?: (sent: number, total: number) => void;
}

export class Assets extends Resource {
  async list(opts: { workspaceId?: string; kind?: string; query?: string; limit?: number; before?: string } = {}): Promise<Asset[]> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/assets`, {
      query: { kind: opts.kind, q: opts.query, limit: opts.limit ?? 50, before: opts.before },
    });
  }
  get(assetId: string): Promise<Asset> {
    return this.c.json("GET", `/api/assets/${id(assetId)}`);
  }
  /** The asset's bytes. */
  async download(assetId: string): Promise<Uint8Array> {
    const res = await this.c.request("GET", `/api/assets/${id(assetId)}/content`, { query: { download: "true" }, timeoutMs: 3600_000 });
    return new Uint8Array(await res.arrayBuffer());
  }
  rename(assetId: string, name: string): Promise<Asset> {
    return this.c.json("PATCH", `/api/assets/${id(assetId)}`, { json: { name } });
  }
  async delete(assetId: string): Promise<void> {
    await this.c.json("DELETE", `/api/assets/${id(assetId)}`);
  }

  /** Upload a Blob/File, ArrayBuffer or typed array. Large files use the resumable chunked upload. */
  async upload(file: FileInput, opts: UploadOptions = {}): Promise<Asset> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    const blob = toBlob(file, opts.mime);
    const name = opts.name ?? (blob as Partial<File>).name;
    if (!name) throw new VireloError("Pass a file name (opts.name)");
    const mime = opts.mime || blob.type || "application/octet-stream";
    const chunked = opts.chunked ?? blob.size > DIRECT_UPLOAD_MAX;
    if (!chunked) {
      const form = new FormData();
      form.append("file", blob.type === mime ? blob : new Blob([blob], { type: mime }), name);
      const a = await this.c.json<Asset>("POST", `/api/workspaces/${ws}/assets`, { body: form, timeoutMs: 3600_000 });
      opts.onProgress?.(blob.size, blob.size);
      return a;
    }
    const up = await this.c.json<Upload>("POST", `/api/workspaces/${ws}/uploads`, {
      json: { name, size_bytes: blob.size, mime },
    });
    return this.sendParts(up, blob, opts.onProgress);
  }

  uploadStatus(uploadId: string): Promise<Upload> {
    return this.c.json("GET", `/api/uploads/${id(uploadId)}`);
  }

  /** Continue an interrupted chunked upload: only the parts the server is missing are sent. */
  async resumeUpload(uploadId: string, file: FileInput, opts: Pick<UploadOptions, "onProgress"> = {}): Promise<Asset> {
    return this.sendParts(await this.uploadStatus(uploadId), toBlob(file), opts.onProgress);
  }

  async abortUpload(uploadId: string): Promise<void> {
    await this.c.json("DELETE", `/api/uploads/${id(uploadId)}`);
  }

  private async sendParts(up: Upload, blob: Blob, onProgress?: (sent: number, total: number) => void): Promise<Asset> {
    if (blob.size !== up.size_bytes) {
      throw new VireloError(`The file is ${blob.size} bytes but upload ${up.id} expects ${up.size_bytes}`);
    }
    const partLen = (n: number) => Math.min(up.part_size, up.size_bytes - (n - 1) * up.part_size);
    const put = async (n: number) => {
      const off = (n - 1) * up.part_size;
      const body = await blob.slice(off, off + partLen(n)).arrayBuffer();
      await this.c.request("PUT", `/api/uploads/${id(up.id)}/parts/${n}`, {
        body,
        headers: { "Content-Type": "application/octet-stream" },
        timeoutMs: 300_000,
      });
    };
    const have = new Set(up.parts_received);
    let sent = [...have].reduce((acc, n) => acc + partLen(n), 0);
    for (let n = 1; n <= up.part_count; n++) {
      if (have.has(n)) continue;
      await put(n);
      sent += partLen(n);
      onProgress?.(sent, up.size_bytes);
    }
    for (let i = 0; i < 2; i++) {
      try {
        return await this.c.json<Asset>("POST", `/api/uploads/${id(up.id)}/complete`, { timeoutMs: 300_000 });
      } catch (e) {
        const missing = e instanceof APIError && e.code === "parts_missing" ? (e.body as { detail?: { missing?: number[] } })?.detail?.missing : undefined;
        if (!missing?.length) throw e;
        for (const n of missing) await put(Number(n));
      }
    }
    throw new VireloError(`Upload ${up.id} could not be completed`);
  }
}

export class Jobs extends Resource {
  kinds(): Promise<JobKind[]> {
    return this.c.json("GET", "/api/jobs/kinds");
  }
  async submit(kind: string, input: Record<string, unknown> = {}, opts: { workspaceId?: string; priority?: number } = {}): Promise<Job> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("POST", `/api/workspaces/${ws}/jobs`, { json: { kind, input, priority: opts.priority ?? 3 } });
  }
  async list(opts: { workspaceId?: string; kind?: string; status?: string; limit?: number } = {}): Promise<Job[]> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/jobs`, { query: { kind: opts.kind, status: opts.status, limit: opts.limit ?? 50 } });
  }
  get(jobId: string): Promise<Job> {
    return this.c.json("GET", `/api/jobs/${id(jobId)}`);
  }
  async cancel(jobId: string): Promise<void> {
    await this.c.json("POST", `/api/jobs/${id(jobId)}/cancel`);
  }
  /** Poll until the job succeeds, fails or is cancelled. Rejects after `timeoutMs` (default 1 hour). */
  async wait(jobId: string, opts: { timeoutMs?: number; pollMs?: number; onUpdate?: (job: Job) => void; signal?: AbortSignal } = {}): Promise<Job> {
    const deadline = Date.now() + (opts.timeoutMs ?? 3600_000);
    for (;;) {
      const job = await this.get(jobId);
      opts.onUpdate?.(job);
      if (TERMINAL.has(job.status)) return job;
      if (Date.now() > deadline) throw new VireloError(`Job ${jobId} is still ${job.status} after the timeout`);
      await this.c.sleep(opts.pollMs ?? 2000, opts.signal);
    }
  }
}

export class Knowledge extends Resource {
  async collections(workspaceId?: string): Promise<Collection[]> {
    const ws = await this.c.workspaceId(workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/knowledge`);
  }
  async createCollection(name: string, opts: { workspaceId?: string; description?: string } = {}): Promise<Collection> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("POST", `/api/workspaces/${ws}/knowledge`, { json: { name, description: opts.description ?? "" } });
  }
  async deleteCollection(collectionId: string): Promise<void> {
    await this.c.json("DELETE", `/api/knowledge/${id(collectionId)}`);
  }
  documents(collectionId: string): Promise<KnowledgeDocument[]> {
    return this.c.json("GET", `/api/knowledge/${id(collectionId)}/documents`);
  }
  /** Index an uploaded asset or a web page. The returned document carries the indexing `job_id`. */
  addDocument(collectionId: string, source: { assetId?: string; url?: string; title?: string }): Promise<KnowledgeDocument> {
    const body: Record<string, string> = {};
    if (source.assetId) body.asset_id = source.assetId;
    if (source.url) body.url = source.url;
    if (source.title) body.title = source.title;
    return this.c.json("POST", `/api/knowledge/${id(collectionId)}/documents`, { json: body });
  }
  getDocument(documentId: string): Promise<KnowledgeDocument> {
    return this.c.json("GET", `/api/knowledge/documents/${id(documentId)}`);
  }
  chunks(documentId: string, opts: { offset?: number; limit?: number } = {}): Promise<Chunk[]> {
    return this.c.json("GET", `/api/knowledge/documents/${id(documentId)}/chunks`, {
      query: { offset: opts.offset ?? 0, limit: opts.limit ?? 50 },
    });
  }
  /** Re-parse and re-embed a document; resolves with the indexing job id. */
  async reindex(documentId: string): Promise<string> {
    return (await this.c.json<{ job_id: string }>("POST", `/api/knowledge/documents/${id(documentId)}/reindex`)).job_id;
  }
  async deleteDocument(documentId: string): Promise<void> {
    await this.c.json("DELETE", `/api/knowledge/documents/${id(documentId)}`);
  }
  async search(query: string, opts: { workspaceId?: string; collectionIds?: string[]; k?: number; rerank?: boolean } = {}): Promise<SearchHit[]> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    const body: Record<string, unknown> = { query, k: opts.k ?? 8, rerank: opts.rerank ?? true };
    if (opts.collectionIds?.length) body.collection_ids = opts.collectionIds;
    return (await this.c.json<{ results: SearchHit[] }>("POST", `/api/workspaces/${ws}/knowledge/search`, { json: body })).results;
  }
}

export class Webhooks extends Resource {
  eventTypes(): Promise<EventType[]> {
    return this.c.json("GET", "/api/webhooks/event-types");
  }
  async list(workspaceId?: string): Promise<Webhook[]> {
    const ws = await this.c.workspaceId(workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/webhooks`);
  }
  /** Create a webhook. The returned `secret` is shown only now: store it to verify signatures. */
  async create(
    url: string,
    opts: { events?: string[]; workspaceId?: string; name?: string; secret?: string; active?: boolean } = {},
  ): Promise<Webhook> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    const body: Record<string, unknown> = { url, events: opts.events ?? ["*"], name: opts.name ?? "", active: opts.active ?? true };
    if (opts.secret) body.secret = opts.secret;
    return this.c.json("POST", `/api/workspaces/${ws}/webhooks`, { json: body });
  }
  get(webhookId: string): Promise<Webhook> {
    return this.c.json("GET", `/api/webhooks/${id(webhookId)}`);
  }
  update(webhookId: string, changes: { url?: string; events?: string[]; name?: string; active?: boolean }): Promise<Webhook> {
    return this.c.json("PATCH", `/api/webhooks/${id(webhookId)}`, { json: changes });
  }
  async delete(webhookId: string): Promise<void> {
    await this.c.json("DELETE", `/api/webhooks/${id(webhookId)}`);
  }
  /** Replace the signing secret. The new `secret` is in the answer, once. */
  rotateSecret(webhookId: string): Promise<Webhook> {
    return this.c.json("POST", `/api/webhooks/${id(webhookId)}/rotate-secret`);
  }
  /** Send a signed `webhook.ping` event now (one attempt). */
  ping(webhookId: string): Promise<WebhookDelivery> {
    return this.c.json("POST", `/api/webhooks/${id(webhookId)}/ping`);
  }
  deliveries(webhookId: string, opts: { status?: string; eventType?: string; limit?: number; before?: string } = {}): Promise<WebhookDelivery[]> {
    return this.c.json("GET", `/api/webhooks/${id(webhookId)}/deliveries`, {
      query: { status: opts.status, event_type: opts.eventType, limit: opts.limit ?? 50, before: opts.before },
    });
  }
  /** One delivery, with its payload and the receiver's (truncated) response body. */
  delivery(deliveryId: string): Promise<WebhookDelivery> {
    return this.c.json("GET", `/api/webhook-deliveries/${id(deliveryId)}`);
  }
  /** Send the same event again (same event id, new delivery, one attempt). */
  redeliver(deliveryId: string): Promise<WebhookDelivery> {
    return this.c.json("POST", `/api/webhook-deliveries/${id(deliveryId)}/redeliver`);
  }
}

export class Events extends Resource {
  /** Recent workspace events, newest first. `type` accepts an exact type or a prefix like "job.*". */
  async list(opts: { workspaceId?: string; type?: string; after?: string; limit?: number } = {}): Promise<VireloEvent[]> {
    const ws = await this.c.workspaceId(opts.workspaceId);
    return this.c.json("GET", `/api/workspaces/${ws}/events`, { query: { type: opts.type, after: opts.after, limit: opts.limit ?? 50 } });
  }
}
