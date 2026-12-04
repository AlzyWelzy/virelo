// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { SSEParser, WebhookSignatureError, computeSignature, constructWebhookEvent, verifyWebhookSignature } from "../src/index.ts";

// Produced by the server's own signer (virelo.services.webhooks.sign) for this exact body.
const SECRET = "whsec_test_secret_0123456789abcdef";
const BODY = '{"created_at":"2026-01-01T00:00:00Z","data":{"msg":"h\\u00e9llo"},"id":"e1","type":"webhook.ping","workspace_id":"w1"}';
const T = 1767225600;
const HEADER = `t=${T},v1=62908e1fcc8100cd1244dd0569608208bf2eaa4ca15eb7c506545476df4974c9`;

describe("webhook signatures", () => {
  it("matches the server's signature", async () => {
    assert.equal(`t=${T},v1=${await computeSignature(SECRET, BODY, T)}`, HEADER);
    await verifyWebhookSignature(SECRET, BODY, HEADER, { now: T + 10 });
    await verifyWebhookSignature(SECRET, new TextEncoder().encode(BODY), HEADER, { now: T });
  });

  it("parses the verified event", async () => {
    const ev = await constructWebhookEvent<{ msg: string }>(BODY, HEADER, SECRET, { now: T });
    assert.equal(ev.type, "webhook.ping");
    assert.equal(ev.data.msg, "héllo");
  });

  it("accepts any of several v1 signatures (secret rotation)", async () => {
    await verifyWebhookSignature(SECRET, BODY, `t=${T},v1=deadbeef,${HEADER.split(",")[1]}`, { now: T });
  });

  for (const [what, secret, body, header, now] of [
    ["a wrong secret", "whsec_other", BODY, HEADER, T],
    ["a changed body", SECRET, BODY.replace("e1", "e2"), HEADER, T],
    ["an old timestamp", SECRET, BODY, HEADER, T + 301],
    ["a future timestamp", SECRET, BODY, HEADER, T - 301],
    ["a missing header", SECRET, BODY, null, T],
    ["no v1", SECRET, BODY, `t=${T}`, T],
    ["a bad timestamp", SECRET, BODY, `t=abc,v1=00`, T],
  ] as const) {
    it(`rejects ${what}`, async () => {
      await assert.rejects(verifyWebhookSignature(secret, body, header, { now }), WebhookSignatureError);
    });
  }

  it("can skip the timestamp check", async () => {
    await verifyWebhookSignature(SECRET, BODY, HEADER, { toleranceSec: 0, now: T + 99_999 });
  });
});

describe("SSE parser", () => {
  it("handles multi-line data, ids, comments and CRLF", () => {
    const p = new SSEParser();
    const out = [": hi", "id: 7", "event: x", "data: a", "data:b", "", "", "data: c\r", "\r"].map((l) => p.line(l)).filter(Boolean);
    assert.deepEqual(out, [{ data: "a\nb", id: "7", event: "x" }, { data: "c" }]);
  });
});
