// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import { test } from "node:test";
import { complete, listModels, normaliseUrl } from "../src/client.ts";
import {
  buildRequest,
  CompletionCache,
  cleanCompletion,
  isMultiline,
  pickContext,
  type Position,
  shouldComplete,
} from "../src/completion.ts";

const at = (text: string, path = "a.py", languageId = "python"): Position => {
  const offset = text.indexOf("|");
  return { text: text.replace("|", ""), offset, path, languageId };
};

test("completes at the end of a line or before closing characters, not inside words or code", () => {
  assert.equal(shouldComplete(at("def f(|")), true);
  assert.equal(shouldComplete(at("print(x|)")), true);
  assert.equal(shouldComplete(at("x = foo(|);")), true);
  assert.equal(shouldComplete(at("na|me = 1")), false);
  assert.equal(shouldComplete(at("x = | + y")), false);
});

test("multi-line on an empty line, one line otherwise", () => {
  assert.equal(isMultiline(at("def f():\n    |\n")), true);
  assert.equal(isMultiline(at("def f():\n    return |")), false);
  const r = buildRequest(at("def f():\n    |"), [], { model: "m", maxLines: 6, contextFiles: 2 });
  assert.equal(r.max_lines, 6);
  assert.equal(r.max_tokens, 288);
  const one = buildRequest(at("x = |"), [], { model: "m", maxLines: 6, contextFiles: 2 });
  assert.equal(one.max_lines, 1);
  assert.equal(one.max_tokens, 64);
});

test("prefix and suffix are clipped around the cursor", () => {
  const big = "a".repeat(20_000) + "|" + "b".repeat(5_000);
  const r = buildRequest(at(big), [], { model: "m", maxLines: 8, contextFiles: 0 });
  assert.equal(r.prefix.length, 8_000);
  assert.equal(r.suffix.length, 2_000);
  assert.deepEqual(r.context, []);
});

test("context: same language first, never the current file, clipped", () => {
  const p = at("x|", "main.py");
  const files = [
    { path: "style.css", text: "body{}", languageId: "css" },
    { path: "main.py", text: "self", languageId: "python" },
    { path: "util.py", text: "u".repeat(10_000), languageId: "python" },
    { path: "empty.py", text: "  ", languageId: "python" },
  ];
  const ctx = pickContext(files, p, 2);
  assert.deepEqual(ctx.map((f) => f.path), ["util.py", "style.css"]);
  assert.equal(ctx[0].text.length, 4_000);
});

test("clean: empty answers show nothing, lines are capped, the text after the cursor is not repeated", () => {
  assert.equal(cleanCompletion("  \n", at("x = |"), 1), null);
  assert.equal(cleanCompletion("a\nb\nc\n", at("\n|"), 2), "a\nb");
  assert.equal(cleanCompletion("a, b)", at("f(|)"), 1), "a, b");
  assert.equal(cleanCompletion("return 1   \n\n", at("  |"), 8), "return 1");
});

test("cache keeps the most recent entries", () => {
  const c = new CompletionCache(2);
  c.set("a", "1");
  c.set("b", null);
  assert.equal(c.get("a"), "1");
  c.set("c", "3"); // evicts b (a was used more recently)
  assert.equal(c.get("b"), undefined);
  assert.equal(c.get("a"), "1");
  c.clear();
  assert.equal(c.get("a"), undefined);
});

test("normaliseUrl", () => {
  assert.equal(normaliseUrl(" https://v.example.org/ "), "https://v.example.org");
  assert.equal(normaliseUrl("https://v.example.org/v1"), "https://v.example.org");
  assert.equal(normaliseUrl("https://v.example.org/api"), "https://v.example.org");
  assert.throws(() => normaliseUrl("v.example.org"));
});

function fakeFetch(status: number, body: unknown, headers: Record<string, string> = {}): typeof fetch {
  return (async (url: string | URL | Request, init?: RequestInit) => {
    (fakeFetch as unknown as { last: unknown }).last = { url: String(url), init };
    return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
  }) as typeof fetch;
}

test("client: outcomes by status, request shape", async () => {
  const req = buildRequest(at("x = |"), [], { model: "virelo-autocomplete", maxLines: 8, contextFiles: 0 });
  const sig = new AbortController().signal;
  const ok = await complete("https://v", "vk_1", req, sig, fakeFetch(200, { completion: "42" }));
  assert.deepEqual(ok, { kind: "ok", completion: "42" });
  const last = (fakeFetch as unknown as { last: { url: string; init: RequestInit } }).last;
  assert.equal(last.url, "https://v/v1/ide/completions");
  const headers = last.init.headers as Record<string, string>;
  assert.equal(headers.authorization, "Bearer vk_1");
  assert.match(headers["user-agent"], /^virelo-vscode/);
  assert.equal(JSON.parse(String(last.init.body)).model, "virelo-autocomplete");
  const refused = await complete("https://v", "k", req, sig, fakeFetch(401, { error: { message: "Invalid API key." } }));
  assert.deepEqual(refused, { kind: "refused", message: "Invalid API key." });
  const busy = await complete("https://v", "k", req, sig, fakeFetch(503, { error: { message: "busy" } }, { "retry-after": "2" }));
  assert.deepEqual(busy, { kind: "busy", retryAfterMs: 2000, message: "busy" });
  const gone = await complete("https://v", "k", req, sig, fakeFetch(404, { error: { message: "no alias" } }));
  assert.equal(gone.kind, "unavailable");
  const aborted = new AbortController();
  aborted.abort();
  const throwing = (async () => {
    throw new Error("aborted");
  }) as unknown as typeof fetch;
  assert.deepEqual(await complete("https://v", "k", req, aborted.signal, throwing), { kind: "cancelled" });
});

test("listModels", async () => {
  assert.deepEqual(await listModels("https://v", "k", fakeFetch(200, { data: [{ id: "a" }, { id: "b" }] })), ["a", "b"]);
  await assert.rejects(listModels("https://v", "k", fakeFetch(401, {})), /refused/);
});
