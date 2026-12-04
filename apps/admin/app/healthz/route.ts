// SPDX-License-Identifier: AGPL-3.0-or-later
// Liveness probe for the container health check: GET /admin/healthz → 200 "ok". No authentication.

export const dynamic = "force-dynamic";

export function GET(): Response {
  return new Response("ok", {
    status: 200,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });
}
