# Webhooks and workspace events

Virelo records what happens in each workspace as **events**: a chat run finished, a job failed, a file
was uploaded, a knowledge document became searchable. A **webhook** sends selected events to your own
service as signed HTTPS `POST` requests. You can use it to notify a chat channel, start a CI pipeline or
feed an automation tool.

Everything runs on your server. Webhooks only go to URLs that a workspace administrator configures, and
nothing is sent anywhere else.

## Who can do what

| Action | Owner | Admin | Member | Viewer | Not in the workspace |
|--------|:-----:|:-----:|:------:|:------:|:--------------------:|
| Read the workspace event log | yes | yes | yes | yes | 404 |
| List, create, edit, delete webhooks | yes | yes | 403 | 403 | 404 |
| See delivery logs, send test events, redeliver | yes | yes | 403 | 403 | 404 |

The database enforces the same rules through row-level security. Members and viewers cannot read
webhook or delivery rows at all, because a webhook URL and the delivered payloads reveal everything that
happens in the workspace. Only Virelo itself can write events, so a user cannot forge an event that would
then be signed and delivered.

## Managing webhooks in the web app

Open **Workspace settings → Webhooks** (visible to owners and admins).

1. Select **Add webhook**. Enter the endpoint URL and choose the events: either all events, including
   types added in later versions, or a selection. Choosing a group such as `job.*` covers every job event.
2. Copy the **signing secret**. It is shown once. Virelo stores it encrypted and never returns it again.
   If you lose it, rotate it.
3. Select **Send test event** to deliver a `webhook.ping` event. Then open **Deliveries** to see the
   response code, the response body (first 2 KB), the payload and any error.

From the menu of each webhook, you can **Edit** it, **Disable** or **Enable** it, **Rotate secret** or
**Delete** it. Rotating takes effect at once: the old secret stops working immediately.

## The request your endpoint receives

```http
POST /your/endpoint HTTP/1.1
Content-Type: application/json
User-Agent: Virelo-Webhooks/0.1.0
Virelo-Signature: t=1764855000,v1=5f2b…e9
Virelo-Event-Id: 6c1d0f8e-…
Virelo-Event-Type: job.succeeded
Virelo-Delivery-Id: 0b7e…
Virelo-Delivery-Attempt: 1

{"created_at":"2026-12-04T13:30:00.123456+00:00","data":{…},"id":"6c1d0f8e-…","type":"job.succeeded","workspace_id":"…"}
```

The body is always this envelope:

| Field | Meaning |
|-------|---------|
| `id` | Event id. It stays the same across retries and redeliveries, so use it to de-duplicate. |
| `type` | Event type, see the catalogue below. |
| `created_at` | When the event happened (ISO 8601, UTC). |
| `workspace_id` | The workspace it happened in. |
| `data` | Type-specific details. If the data would exceed 64 KB, the largest values are dropped and `"truncated": true` is added. Ids and statuses are always kept. |

## Event catalogue

`GET /api/webhooks/event-types` returns the same list.

| Type | When | `data` fields |
|------|------|---------------|
| `run.succeeded` | A chat turn finished and the answer was saved | `run_id`, `conversation_id`, `status`, `usage`, `created_by`, `output` (the answer, up to 16,000 characters) |
| `run.failed` | A chat turn failed | `run_id`, `conversation_id`, `status`, `error`, `created_by` |
| `run.cancelled` | A chat turn was cancelled | same as `run.failed` |
| `job.succeeded` | A background job finished | `job_id`, `kind`, `status`, `error`, `output`, `created_by` |
| `job.failed` | A job failed after its retries | same as `job.succeeded` |
| `job.cancelled` | A job was cancelled | same as `job.succeeded` |
| `asset.created` | A file was uploaded or generated | `asset_id`, `name`, `kind`, `mime`, `size_bytes`, `sha256`, `source`, `job_id`, `parent_id`, `created_by`, `url` |
| `knowledge.document.ready` | A knowledge document was indexed and is searchable | `document_id`, `collection_id`, `asset_id`, `title`, `source_url`, `status`, `chunk_count`, `version`, `error` |
| `knowledge.document.failed` | Indexing a knowledge document failed | same as `knowledge.document.ready` |
| `social.post.published` | A social media post was published to one account | `post_id`, `target_id`, `account_id`, `platform`, `handle`, `dry_run`, `url`, `external_id`, `error` |
| `social.post.failed` | Publishing a post to one account failed | same as `social.post.published` |
| `webhook.ping` | A test event, sent only to the webhook it was requested for | `webhook_id`, `message`, `requested_by` |

Event filters accept exact types (`job.failed`), group prefixes (`job.*`, `knowledge.*`) and `*` for all
events. `webhook.ping` is never matched by a filter; it is only sent with **Send test event**.

The `url` in `asset.created` is a path on your Virelo server. Fetching it requires an API key of a
workspace member.

## Verifying the signature

Every request carries:

```
Virelo-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>
```

The key is the full secret string, including its `whsec_` prefix, as UTF-8 bytes. The signed message is the
timestamp, a dot and the **exact bytes of the request body**. To verify a request:

1. Read the raw body before any JSON parsing. Frameworks that re-serialise JSON change the bytes and
   break the signature.
2. Split the header on `,`. Take `t` and every `v1` value. More than one `v1` may appear in future
   versions; accept the request if any of them matches.
3. Reject the request if `t` is more than **5 minutes** away from your clock. This is the replay window:
   a captured request cannot be replayed later, because the timestamp is part of the signed message.
4. Compute the HMAC and compare it with a **constant-time** comparison.
5. De-duplicate on the event `id` (or the `Virelo-Event-Id` header). Delivery is at-least-once, so a
   valid request can arrive twice. A replay within the 5-minute window is also caught this way.

Each attempt is signed with a fresh timestamp, so retries that arrive hours later still verify.

### Python (standard library)

```python
import hashlib
import hmac
import time

TOLERANCE = 300  # seconds


def verify(secret: str, body: bytes, header: str) -> bool:
    t, sigs = None, []
    for part in header.split(","):
        k, _, v = part.strip().partition("=")
        if k == "t" and v.isascii() and v.isdigit():
            t = int(v)
        elif k == "v1" and v:
            sigs.append(v.encode())
    if t is None or not sigs or abs(time.time() - t) > TOLERANCE:
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest().encode()
    return any(hmac.compare_digest(expected, s) for s in sigs)


# Flask example
from flask import Flask, abort, request

app = Flask(__name__)
SECRET = "whsec_..."
seen: set[str] = set()  # use a database or cache with a TTL in production


@app.post("/virelo")
def virelo_hook():
    if not verify(SECRET, request.get_data(), request.headers.get("Virelo-Signature", "")):
        abort(400)
    event = request.get_json()
    if event["id"] in seen:
        return "", 204
    seen.add(event["id"])
    print(event["type"], event["data"])
    return "", 204
```

With the [Python SDK](SDK.md): `virelo.webhooks.construct_event(raw_body, header, secret)` verifies and
parses in one call and raises `WebhookSignatureError` otherwise.

### Node.js (standard library)

```js
import { createHmac, timingSafeEqual } from "node:crypto";
import express from "express";

const SECRET = process.env.VIRELO_WEBHOOK_SECRET;
const TOLERANCE = 300;

function verify(secret, rawBody, header = "") {
  let t = null;
  const sigs = [];
  for (const part of header.split(",")) {
    const [k, v] = part.trim().split(/=(.*)/s);
    if (k === "t" && /^\d+$/.test(v)) t = Number(v);
    else if (k === "v1" && v) sigs.push(v);
  }
  if (t === null || sigs.length === 0 || Math.abs(Date.now() / 1000 - t) > TOLERANCE) return false;
  const expected = Buffer.from(createHmac("sha256", secret).update(`${t}.`).update(rawBody).digest("hex"));
  return sigs.some((s) => {
    const b = Buffer.from(s);
    return b.length === expected.length && timingSafeEqual(b, expected);
  });
}

const app = express();
app.post("/virelo", express.raw({ type: "application/json" }), (req, res) => {
  if (!verify(SECRET, req.body, req.get("Virelo-Signature"))) return res.sendStatus(400);
  const event = JSON.parse(req.body.toString("utf8"));
  console.log(event.type, event.data);
  res.sendStatus(204);
});
app.listen(3000);
```

With the [TypeScript SDK](SDK.md): `await constructWebhookEvent(rawBody, header, secret)` works in Node.js,
Deno, Bun and edge runtimes (Web Crypto).

### Shell (for debugging)

```bash
# body.json holds the exact body, header is the Virelo-Signature value
t=$(sed -E 's/.*t=([0-9]+).*/\1/' <<<"$header")
printf '%s.' "$t" | cat - body.json | openssl dgst -sha256 -hmac "$SECRET" -hex
```

## Delivery rules

- **Success** is any `2xx` answer within 15 seconds per network operation and 30 seconds per attempt.
  Answer quickly and do slow work in the background.
- **Retries.** A failed attempt (a non-2xx answer, a timeout or a connection error) is retried after
  30 s, 2 min, 10 min, 30 min, 1 h, 3 h, 6 h and 12 h. That is 9 attempts over about 23 hours. Retries are
  driven by a durable Temporal workflow, so they survive worker restarts and reboots.
- **`410 Gone`** stops the retries for that delivery at once.
- **Redirects are not followed.** A `3xx` counts as a failure; configure the final URL.
- **Auto-disable.** When 5 deliveries in a row have failed every retry, the webhook is switched off. The
  reason is shown in the settings, and the action is written to the audit log. Enabling it again resets
  the counter. A failed test event or manual redelivery does not count towards the limit.
- **Redelivery.** Any delivery can be sent again from the delivery log (or with
  `POST /api/webhook-deliveries/{id}/redeliver`). A redelivery sends the same body, with the same event
  id, as a new delivery with a single attempt. Test events and redeliveries are limited to 20 per minute
  per user.
- **Order** is not guaranteed. Use `created_at` if order matters.
- **Disabling or deleting** a webhook cancels its pending retries at their next attempt.
- **Retention.** Events and finished deliveries are pruned after 30 days.

## Security

- **Where webhooks may go.** A host on the public internet must use `https://`. `http://` (or `https://`) is
  allowed only for a host on your own local network: every address the name resolves to is private
  (RFC 1918 IPv4 or unique-local IPv6), for example `http://nas.lan:8123/…` or `http://192.168.1.20/…`.
  Loopback, link-local (including cloud metadata at `169.254.169.254` and `fd00:ec2::254`), carrier-grade
  NAT, reserved addresses, NAT64 and 6to4 forms of them, a name that resolves to a mix of public and private
  addresses, and the networks of Virelo's own containers are always refused. One rule
  (`virelo.security.outbound`) is shared by workspace webhooks, the administrators' alert webhook and
  automation HTTP request steps.
- The check runs when the webhook is saved (a 422 with the reason), when it is switched back on, before
  **every delivery**, and again **at every connection**. The delivery client resolves the host itself,
  checks every address and connects to that exact address, so DNS rebinding (a name that resolves to an
  allowed address at save time and to an internal one later) is also refused. TLS still verifies the
  original host name. Proxies from the environment are ignored.
- A webhook whose URL is no longer allowed when a delivery is sent (for example an `http://` URL to a public
  host saved before the `https://` rule) is **switched off**, with the reason in `disabled_reason` and a
  `webhook.auto_disable` audit entry. It is not deleted: change the URL to `https://` and switch it on again.
- **Credentials in URLs** (`https://user:pass@…`) are refused. Put credentials in your receiver's own
  configuration and rely on the signature.
- **Secrets** are generated with 256 bits of randomness (`whsec_…`), stored encrypted with a per-webhook
  key derivation (`webhook:<id>`) and never returned after creation or rotation. The settings show only a
  short hint (`whsec_Ab12…`). You can supply your own secret of at least 24 characters through the API.
- **Response bodies** are stored only up to 2 KB, for the delivery log.
- **Audit log**: creating, updating, deleting, rotating the secret of and redelivering through a webhook,
  and automatic disabling, are all audited.

## API

All endpoints are under `/api` and accept a session cookie (web app) or an API key
(`Authorization: Bearer vk_…`).

| Method and path | Purpose |
|-----------------|---------|
| `GET /webhooks/event-types` | Event catalogue: `[{type, description}]` |
| `GET /workspaces/{ws}/webhooks` | List the workspace's webhooks (owners and admins) |
| `POST /workspaces/{ws}/webhooks` | Create: `{url, events?: ["*"], name?, secret?, active?: true}`. The response includes `secret`, once. Limit of 25 per workspace. |
| `GET /webhooks/{id}` | One webhook |
| `PATCH /webhooks/{id}` | Update any of `url`, `events`, `name`, `active` |
| `DELETE /webhooks/{id}` | Delete it and its delivery log |
| `POST /webhooks/{id}/rotate-secret` | New secret. The response includes `secret`, once. |
| `POST /webhooks/{id}/ping` | Send a `webhook.ping` event (one attempt). Returns the delivery (202). |
| `GET /webhooks/{id}/deliveries?status=&event_type=&before=&limit=` | Delivery log, newest first (max 200) |
| `GET /webhook-deliveries/{id}` | One delivery, including `payload` and `response_body` |
| `POST /webhook-deliveries/{id}/redeliver` | Send it again as a new single-attempt delivery (202) |
| `GET /workspaces/{ws}/events?type=&after=&limit=` | The workspace event log, newest first (any member). `type` accepts `job.failed` or `job.*`. |

A webhook object looks like this:

```json
{
  "id": "…", "workspace_id": "…", "name": "CI", "url": "https://ci.example.com/hooks/virelo",
  "events": ["job.*"], "active": true, "disabled_reason": "", "failure_count": 0,
  "secret_hint": "whsec_Ab12…", "last_success_at": "…", "last_failure_at": null,
  "created_at": "…", "updated_at": "…"
}
```

A delivery has `id`, `webhook_id`, `event_id`, `event_type`, `status` (`pending`, `retrying`, `succeeded`,
`failed` or `cancelled`), `attempts`, `max_attempts`, `response_status`, `error`, `duration_ms`,
`redelivery_of`, `created_at`, `last_attempt_at`, `next_attempt_at` and `finished_at`.

Errors: `422` for an invalid or private URL or an unknown event type, `403` for members and viewers, `404`
for workspaces you are not in, `409` when the webhook is disabled (for ping and redeliver) or the limit is
reached, `429` for too many manual sends, and `503` if the delivery system (Temporal) is unavailable.

## Operator notes

- Deliveries run in the **worker** container, which needs outbound internet access (it has it through the
  `backend` network). If your server reaches the internet only through a proxy, note that webhook
  deliveries deliberately ignore proxy environment variables.
- There is nothing to configure. Webhooks are off until a workspace administrator adds one.
- If Temporal is unavailable when an event happens, its deliveries are marked `failed` with
  "Could not be queued". Redeliver them from the log once Temporal is back.
- Delivery workflows are named `webhook-delivery-<delivery id>` in the Temporal UI.
- The tables are `workspace_events`, `webhooks` and `webhook_deliveries` (migration `devplatform_01`).
  `tests/sql/rls_devplatform.sql` checks their row-level security.
