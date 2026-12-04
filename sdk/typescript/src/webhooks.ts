// SPDX-License-Identifier: AGPL-3.0-or-later
// Verify incoming Virelo webhooks with the Web Crypto API (Node 20+, Deno, Bun, browsers, edge runtimes).
//
//   Virelo-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>

import { VireloError } from "./errors.ts";
import type { VireloEvent } from "./types.ts";

export const SIGNATURE_HEADER = "Virelo-Signature";
export const DEFAULT_TOLERANCE_SEC = 300;

export class WebhookSignatureError extends VireloError {
  constructor(message: string) {
    super(message);
    this.name = "WebhookSignatureError";
  }
}

const enc = new TextEncoder();

function toBytes(body: string | Uint8Array | ArrayBuffer): Uint8Array {
  if (typeof body === "string") return enc.encode(body);
  return body instanceof Uint8Array ? body : new Uint8Array(body);
}

function hex(buf: ArrayBuffer): string {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

/** HMAC-SHA256 of "<timestamp>." + body, hex encoded. */
export async function computeSignature(secret: string, body: string | Uint8Array | ArrayBuffer, timestamp: number): Promise<string> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const raw = toBytes(body);
  const msg = new Uint8Array(enc.encode(`${timestamp}.`).length + raw.length);
  msg.set(enc.encode(`${timestamp}.`));
  msg.set(raw, msg.length - raw.length);
  return hex(await crypto.subtle.sign("HMAC", key, msg));
}

/**
 * Throws WebhookSignatureError unless `header` is a valid, fresh signature of the exact raw `body`.
 * Pass the body before JSON parsing (e.g. `await request.text()`).
 */
export async function verifyWebhookSignature(
  secret: string,
  body: string | Uint8Array | ArrayBuffer,
  header: string | null | undefined,
  opts: { toleranceSec?: number; now?: number } = {},
): Promise<void> {
  let t: number | null = null;
  const sigs: string[] = [];
  for (const part of (header ?? "").split(",")) {
    const i = part.indexOf("=");
    if (i < 0) continue;
    const k = part.slice(0, i).trim();
    const v = part.slice(i + 1).trim();
    if (k === "t") t = /^\d+$/.test(v) ? Number(v) : NaN;
    else if (k === "v1" && v) sigs.push(v);
  }
  if (t === null || Number.isNaN(t) || sigs.length === 0) {
    throw new WebhookSignatureError("The signature header has no valid timestamp or no v1 signature");
  }
  const tolerance = opts.toleranceSec ?? DEFAULT_TOLERANCE_SEC;
  const now = opts.now ?? Date.now() / 1000;
  if (tolerance > 0 && Math.abs(now - t) > tolerance) {
    throw new WebhookSignatureError("The signature timestamp is outside the tolerance (possible replay)");
  }
  const expected = await computeSignature(secret, body, t);
  if (!sigs.some((s) => timingSafeEqual(expected, s))) throw new WebhookSignatureError("The signature does not match");
}

/** Verify, then parse the event. De-duplicate on `event.id`: a delivery can arrive more than once. */
export async function constructWebhookEvent<T = Record<string, unknown>>(
  body: string | Uint8Array | ArrayBuffer,
  header: string | null | undefined,
  secret: string,
  opts: { toleranceSec?: number; now?: number } = {},
): Promise<VireloEvent<T>> {
  await verifyWebhookSignature(secret, body, header, opts);
  const text = typeof body === "string" ? body : new TextDecoder().decode(toBytes(body));
  return JSON.parse(text) as VireloEvent<T>;
}
