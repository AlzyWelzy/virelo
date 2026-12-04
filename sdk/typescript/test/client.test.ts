// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { APIConnectionError, APIError, Virelo, VireloError } from "../src/index.ts";
import { FakeAPI, RUN, json, sse } from "./helpers.ts";

const WS = [{ id: "w1", name: "Main", role: "owner", created_at: null, member_count: 1 }];

describe("client basics", () => {
  it("strips /api from the base URL and sends the key", async () => {
    const api = new FakeAPI().on("GET /api/auth/me", { user: { email: "a@b.c" }, workspaces: [] });
    const v = api.client();
    assert.equal(v.baseUrl, "https://virelo.test");
    const me = await v.me();
    assert.equal(me.user.email, "a@b.c");
    assert.equal(api.calls[0]!.headers.get("authorization"), "Bearer vk_test");
    assert.match(api.calls[0]!.headers.get("user-agent") ?? "", /^virelo-js\//);
  });

  it("requires a base URL and a known scheme", () => {
    const saved = process.env.VIRELO_BASE_URL;
    delete process.env.VIRELO_BASE_URL;
    try {
      assert.throws(() => new Virelo({}), VireloError);
      assert.throws(() => new Virelo({ baseUrl: "ftp://x" }), /http/);
    } finally {
      if (saved !== undefined) process.env.VIRELO_BASE_URL = saved;
    }
  });

  it("reads settings from the environment", async () => {
    process.env.VIRELO_BASE_URL = "http://env.test";
    process.env.VIRELO_API_KEY = "vk_env";
    try {
      const api = new FakeAPI().on("GET /api/workspaces", WS);
      const v = new Virelo({ fetch: api.fetch });
      assert.equal(v.baseUrl, "http://env.test");
      await v.workspaces.list();
      assert.equal(api.calls[0]!.headers.get("authorization"), "Bearer vk_env");
    } finally {
      delete process.env.VIRELO_BASE_URL;
      delete process.env.VIRELO_API_KEY;
    }
  });

  it("resolves the default workspace once", async () => {
    const api = new FakeAPI().on("GET /api/workspaces", WS).on("GET /api/workspaces/w1/jobs", []);
    const v = api.client();
    await v.jobs.list();
    await v.jobs.list({ status: "running" });
    assert.deepEqual(
      api.calls.map((c) => c.path),
      ["/api/workspaces", "/api/workspaces/w1/jobs", "/api/workspaces/w1/jobs"],
    );
    assert.equal(api.calls[2]!.query.get("status"), "running");
    assert.equal(api.calls[1]!.query.get("status"), null);
  });

  it("encodes ids in paths", async () => {
    const api = new FakeAPI().on("GET /api/jobs/a%2Fb", { id: "a/b" });
    await api.client().jobs.get("a/b");
    assert.equal(api.calls[0]!.path, "/api/jobs/a%2Fb");
  });
});

describe("errors and retries", () => {
  it("maps detail strings, validation lists and coded details", async () => {
    const api = new FakeAPI()
      .on("GET /api/jobs/x", () => json({ detail: "Not found" }, 404))
      .on("POST /api/workspaces/w1/webhooks", () =>
        json({ detail: [{ loc: ["body", "url"], msg: "must be public" }] }, 422),
      )
      .on("POST /api/uploads/u/complete", () => json({ detail: { code: "parts_missing", missing: [2] } }, 409));
    const v = api.client({ workspaceId: "w1" });
    await assert.rejects(v.jobs.get("x"), (e: unknown) => e instanceof APIError && e.isNotFound && e.message === "Not found");
    await assert.rejects(v.webhooks.create("http://10.0.0.1"), (e: unknown) => e instanceof APIError && e.status === 422 && e.message === "url: must be public");
    await assert.rejects(v.json("POST", "/api/uploads/u/complete"), (e: unknown) => e instanceof APIError && e.code === "parts_missing");
  });

  it("retries 503 for GET but not for POST", async () => {
    const api = new FakeAPI()
      .on("GET /api/jobs/j", (_c, n) => (n < 3 ? json({ detail: "busy" }, 503) : json({ id: "j" })))
      .on("POST /api/jobs/j/cancel", () => json({ detail: "busy" }, 503));
    const v = api.client();
    assert.equal((await v.jobs.get("j")).id, "j");
    await assert.rejects(v.jobs.cancel("j"), (e: unknown) => e instanceof APIError && e.status === 503);
    assert.equal(api.calls.filter((c) => c.method === "POST").length, 1);
  });

  it("retries 429 for any method, then gives up", async () => {
    const api = new FakeAPI().on("POST /api/workspaces/w1/jobs", () => json({ detail: "slow down" }, 429, { "retry-after": "1" }));
    const v = api.client({ workspaceId: "w1", maxRetries: 2 });
    await assert.rejects(v.jobs.submit("x"), (e: unknown) => e instanceof APIError && e.isRateLimited);
    assert.equal(api.calls.length, 3);
  });

  it("turns network failures into APIConnectionError, retrying only safe methods", async () => {
    let n = 0;
    const v = new Virelo({
      baseUrl: "http://down.test",
      fetch: async () => {
        n++;
        throw new TypeError("fetch failed", { cause: new Error("ECONNREFUSED") });
      },
    });
    v.sleep = async () => undefined;
    await assert.rejects(v.jobs.get("j"), (e: unknown) => e instanceof APIConnectionError && /ECONNREFUSED/.test(e.message));
    assert.equal(n, 3);
    n = 0;
    await assert.rejects(v.jobs.cancel("j"), APIConnectionError);
    assert.equal(n, 1);
  });
});

describe("chat and run events", () => {
  const done = { ...RUN, status: "succeeded" };

  it("streams a turn in a new conversation and accumulates the text", async () => {
    const api = new FakeAPI()
      .on("POST /api/workspaces/w1/conversations", { id: "c1" })
      .on("POST /api/conversations/c1/messages", { message: { id: "m1" }, run: RUN })
      .on("GET /api/runs/r1/events", () =>
        sse([
          { id: "1", data: { type: "thinking", delta: "hmm" } },
          { id: "2", data: { type: "text", delta: "Hel" } },
          { id: "3", data: { type: "text", delta: "lo\nthere" } },
          { id: "4", data: { type: "done", run: done } },
        ]),
      );
    const s = await api.client({ workspaceId: "w1" }).chat.stream("  say   hello  ");
    const types: string[] = [];
    for await (const ev of s) types.push(ev.type);
    assert.deepEqual(types, ["thinking", "text", "text", "done"]);
    assert.equal(s.text, "Hello\nthere");
    assert.equal(s.run.status, "succeeded");
    assert.equal(s.events[1]!.eventId, "2");
    assert.deepEqual(api.calls[0]!.body, { title: "say hello" });
    assert.equal(api.calls.at(-1)!.headers.get("accept"), "text/event-stream");
  });

  it("resumes with Last-Event-ID after the stream drops", async () => {
    const api = new FakeAPI().on("GET /api/runs/r1/events", (c, n) => {
      if (n === 1) return sse([{ id: "1", data: { type: "text", delta: "a" } }]);
      assert.equal(c.headers.get("last-event-id"), "1");
      return sse([
        { id: "2", data: { type: "text", delta: "b" } },
        { id: "3", data: { type: "done", run: done } },
      ]);
    });
    const out: string[] = [];
    for await (const ev of api.client().runs.events("r1")) out.push(ev.type === "text" ? ev.delta : ev.type);
    assert.deepEqual(out, ["a", "b", "done"]);
  });

  it("ask() returns the stored answer", async () => {
    const api = new FakeAPI()
      .on("POST /api/conversations/c1/messages", { message: { id: "m1" }, run: RUN })
      .on("GET /api/runs/r1/events", () => sse([{ data: { type: "text", delta: "PO" } }, { data: { type: "done", run: done } }]))
      .on("GET /api/conversations/c1", { messages: [{ role: "assistant", run_id: "r1", content: "PONG" }] });
    const res = await api.client().chat.ask("ping", { conversationId: "c1" });
    assert.equal(res.answer, "PONG");
    assert.equal(res.run.status, "succeeded");
    assert.equal(res.conversation_id, "c1");
  });

  it("raises APIError when the event stream is refused", async () => {
    const api = new FakeAPI().on("GET /api/runs/r9/events", () => json({ detail: "Not found" }, 404));
    const it = api.client().runs.events("r9");
    await assert.rejects(it.next(), (e: unknown) => e instanceof APIError && e.status === 404);
  });
});

describe("assets", () => {
  const ASSET = { id: "a1", name: "x.txt", size_bytes: 10 };

  it("uploads small files as multipart", async () => {
    const api = new FakeAPI().on("POST /api/workspaces/w1/assets", ASSET);
    const progress: number[] = [];
    const a = await api.client({ workspaceId: "w1" }).assets.upload(new TextEncoder().encode("hello"), {
      name: "x.txt",
      mime: "text/plain",
      onProgress: (s) => progress.push(s),
    });
    assert.equal(a.id, "a1");
    const form = api.calls[0]!.body as FormData;
    assert.ok(form instanceof FormData);
    const f = form.get("file") as File;
    assert.equal(f.name, "x.txt");
    assert.equal(f.type, "text/plain");
    assert.equal(await f.text(), "hello");
    assert.deepEqual(progress, [5]);
  });

  it("requires a name for nameless input", async () => {
    await assert.rejects(new FakeAPI().client({ workspaceId: "w1" }).assets.upload(new Uint8Array(1)), /name/);
  });

  it("uploads in parts and re-sends parts the server reports missing", async () => {
    const data = new TextEncoder().encode("abcdefghij");
    const parts = new Map<number, string>();
    const api = new FakeAPI()
      .on("POST /api/workspaces/w1/uploads", { id: "u1", name: "x", size_bytes: 10, part_size: 4, part_count: 3, parts_received: [] })
      .on("POST /api/uploads/u1/complete", (_c, n) => (n === 1 ? json({ detail: { code: "parts_missing", missing: [2] } }, 409) : json(ASSET)));
    for (const n of [1, 2, 3]) {
      api.on(`PUT /api/uploads/u1/parts/${n}`, (c) => {
        parts.set(n, new TextDecoder().decode(c.body as ArrayBuffer));
        return json({ part: n });
      });
    }
    const seen: number[] = [];
    const a = await api.client({ workspaceId: "w1" }).assets.upload(data, { name: "x", chunked: true, onProgress: (s) => seen.push(s) });
    assert.equal(a.id, "a1");
    assert.deepEqual([...parts.entries()].sort(), [[1, "abcd"], [2, "efgh"], [3, "ij"]]);
    assert.deepEqual(seen, [4, 8, 10]);
    assert.equal(api.calls.filter((c) => c.path === "/api/uploads/u1/parts/2").length, 2);
  });

  it("resumes only the missing parts", async () => {
    const api = new FakeAPI()
      .on("GET /api/uploads/u1", { id: "u1", name: "x", size_bytes: 10, part_size: 4, part_count: 3, parts_received: [1, 3] })
      .on("PUT /api/uploads/u1/parts/2", { part: 2 })
      .on("POST /api/uploads/u1/complete", ASSET);
    await api.client().assets.resumeUpload("u1", new Blob(["abcdefghij"]));
    assert.deepEqual(api.calls.map((c) => `${c.method} ${c.path}`), ["GET /api/uploads/u1", "PUT /api/uploads/u1/parts/2", "POST /api/uploads/u1/complete"]);
    await assert.rejects(api.client().assets.resumeUpload("u1", new Blob(["short"])), /expects 10/);
  });

  it("downloads bytes", async () => {
    const api = new FakeAPI().on("GET /api/assets/a1/content", () => new Response("raw"));
    const b = await api.client().assets.download("a1");
    assert.equal(new TextDecoder().decode(b), "raw");
    assert.equal(api.calls[0]!.query.get("download"), "true");
  });
});

describe("jobs, knowledge, webhooks, events", () => {
  it("waits for a job", async () => {
    const api = new FakeAPI().on("GET /api/jobs/j1", (_c, n) => json({ id: "j1", status: n < 3 ? "running" : "succeeded" }));
    const seen: string[] = [];
    const job = await api.client().jobs.wait("j1", { onUpdate: (j) => seen.push(j.status) });
    assert.equal(job.status, "succeeded");
    assert.deepEqual(seen, ["running", "running", "succeeded"]);
  });

  it("times out waiting for a job", async () => {
    const api = new FakeAPI().on("GET /api/jobs/j1", { id: "j1", status: "queued" });
    await assert.rejects(api.client().jobs.wait("j1", { timeoutMs: -1 }), /still queued/);
  });

  it("searches knowledge", async () => {
    const api = new FakeAPI().on("POST /api/workspaces/w1/knowledge/search", { results: [{ text: "hit", score: 0.9 }] });
    const hits = await api.client({ workspaceId: "w1" }).knowledge.search("q", { collectionIds: ["k1"], k: 3 });
    assert.equal(hits[0]!.text, "hit");
    assert.deepEqual(api.calls[0]!.body, { query: "q", k: 3, rerank: true, collection_ids: ["k1"] });
  });

  it("manages webhooks", async () => {
    const api = new FakeAPI()
      .on("POST /api/workspaces/w1/webhooks", { id: "h1", secret: "whsec_x" })
      .on("PATCH /api/webhooks/h1", { id: "h1", active: false })
      .on("POST /api/webhooks/h1/ping", () => json({ id: "d1", status: "pending" }, 202))
      .on("GET /api/webhooks/h1/deliveries", [{ id: "d1" }])
      .on("POST /api/webhook-deliveries/d1/redeliver", () => json({ id: "d2", redelivery_of: "d1" }, 202))
      .on("DELETE /api/webhooks/h1", () => json(null, 204));
    const v = api.client({ workspaceId: "w1" });
    const h = await v.webhooks.create("https://example.com/hook", { events: ["job.*"], name: "ci" });
    assert.equal(h.secret, "whsec_x");
    assert.deepEqual(api.calls[0]!.body, { url: "https://example.com/hook", events: ["job.*"], name: "ci", active: true });
    await v.webhooks.update("h1", { active: false });
    assert.deepEqual(api.calls[1]!.body, { active: false });
    assert.equal((await v.webhooks.ping("h1")).status, "pending");
    assert.equal((await v.webhooks.deliveries("h1", { status: "failed" })).length, 1);
    assert.equal(api.calls[3]!.query.get("status"), "failed");
    assert.equal((await v.webhooks.redeliver("d1")).redelivery_of, "d1");
    assert.equal(await v.webhooks.delete("h1"), undefined);
  });

  it("lists events with a type filter", async () => {
    const api = new FakeAPI().on("GET /api/workspaces/w1/events", [{ id: "e1", type: "job.succeeded", data: {} }]);
    const ev = await api.client({ workspaceId: "w1" }).events.list({ type: "job.*" });
    assert.equal(ev[0]!.type, "job.succeeded");
    assert.equal(api.calls[0]!.query.get("type"), "job.*");
  });
});
