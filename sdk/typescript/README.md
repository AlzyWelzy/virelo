# Virelo TypeScript SDK

A typed client for the [Virelo](../../README.md) API. It is ESM only, built on `fetch`, and has no runtime
dependencies. It runs on Node.js 20.3+, Deno, Bun, browsers and edge runtimes.

```bash
npm install ./sdk/typescript        # from a checkout; or build a tarball with `npm pack`
```

## Quick start

Create an API key in Virelo under **Settings, API keys**. Then:

```ts
import { Virelo } from "virelo";

const v = new Virelo({
  baseUrl: "https://virelo.example.com", // or $VIRELO_BASE_URL
  apiKey: process.env.VIRELO_API_KEY,    // a vk_... key
  // workspaceId: "...",                 // or $VIRELO_WORKSPACE; defaults to your first workspace
});

const me = await v.me();
console.log(me.user.email, me.workspaces.map((w) => w.name));
```

Every method returns the API's own JSON shapes (snake_case fields), typed in `types.ts`.

## Chat with streaming

```ts
const stream = await v.chat.stream("Summarise our onboarding guide");
for await (const ev of stream) {
  if (ev.type === "text") process.stdout.write(ev.delta);
  if (ev.type === "tool_call") console.error(`\n[tool ${ev.name}]`);
}
console.log("\nstatus:", stream.run.status, "conversation:", stream.conversationId);

// Or wait for the whole answer:
const res = await v.chat.ask("And in one sentence?", { conversationId: stream.conversationId });
console.log(res.answer);
```

If the connection drops, the stream reconnects and resumes from the last event it received
(`Last-Event-ID`). Pass `signal` to stop it.

## Files

```ts
import { openAsBlob } from "node:fs";

const asset = await v.assets.upload(await openAsBlob("report.pdf"), {
  name: "report.pdf",
  mime: "application/pdf",
  onProgress: (sent, total) => console.log(`${sent}/${total}`),
});
const bytes = await v.assets.download(asset.id);
```

Files over 64 MB use the resumable chunked upload automatically, and `chunked: true` forces it. To continue
an interrupted chunked upload, call `v.assets.resumeUpload(uploadId, file)`: it sends only the parts the
server is missing.

## Jobs, knowledge and search

```ts
const job = await v.jobs.submit("image.generate", { prompt: "a lighthouse at dusk" });
const done = await v.jobs.wait(job.id, { onUpdate: (j) => console.log(j.status, j.progress) });

const col = await v.knowledge.createCollection("Handbook");
const doc = await v.knowledge.addDocument(col.id, { assetId: asset.id });
await v.jobs.wait(doc.job_id!);
const hits = await v.knowledge.search("parental leave policy", { collectionIds: [col.id], k: 5 });
```

## Webhooks

Workspace owners and admins can manage webhooks:

```ts
const hook = await v.webhooks.create("https://hooks.example.com/virelo", { events: ["job.*", "asset.created"] });
console.log("store this secret:", hook.secret); // shown only once
await v.webhooks.ping(hook.id);
const deliveries = await v.webhooks.deliveries(hook.id, { status: "failed" });
await v.webhooks.redeliver(deliveries[0]!.id);
```

To verify incoming deliveries, check the signature against the raw body. The verifier uses Web Crypto, so it
works in any runtime:

```ts
import { constructWebhookEvent, WebhookSignatureError } from "virelo";

export async function POST(req: Request) {
  const body = await req.text(); // the raw body, before JSON parsing
  try {
    const event = await constructWebhookEvent(body, req.headers.get("Virelo-Signature"), process.env.VIRELO_WEBHOOK_SECRET!);
    // De-duplicate on event.id: a delivery can arrive more than once.
    console.log(event.type, event.data);
    return new Response(null, { status: 204 });
  } catch (e) {
    if (e instanceof WebhookSignatureError) return new Response("bad signature", { status: 400 });
    throw e;
  }
}
```

See [docs/WEBHOOKS.md](../../docs/WEBHOOKS.md) for the event catalogue and delivery rules.

## Errors and retries

- A non-2xx answer throws `APIError`, which carries `status`, `code` and `body`. Its `message` is the
  server's `detail`. A resource in a workspace you do not belong to answers 404 (`err.isNotFound`).
- Network failures and timeouts throw `APIConnectionError`.
- 429, 502, 503 and 504 answers and network failures are retried with exponential backoff (`maxRetries`,
  default 2). Only requests that are safe to repeat (GET, PUT, DELETE) are retried after a server error or a
  network failure; a 429 is retried for any method, because the server refused it before doing any work.

## Development

```bash
npm install
npm run typecheck
npm test          # node --test, needs Node 22.18+ (runs the .ts tests directly)
npm run build     # emits dist/
```

## Licence

AGPL-3.0-or-later, like the rest of Virelo.
