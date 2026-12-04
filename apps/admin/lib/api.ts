// SPDX-License-Identifier: AGPL-3.0-or-later
// Same-origin JSON client for the Virelo API. Auth is an HttpOnly session cookie set by the API.
// Note: the API lives at /api (not under /admin), so paths here are absolute.

export class ApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

type ValidationItem = { msg?: string; loc?: (string | number)[] };

function humanField(loc: (string | number)[] | undefined): string {
  if (!loc || loc.length === 0) return "";
  const parts = loc.filter((p) => p !== "body" && p !== "query" && p !== "path");
  const last = parts[parts.length - 1];
  if (last === undefined || typeof last === "number") return "";
  const s = String(last).replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function cleanMsg(msg: string): string {
  // Pydantic prefixes messages like "Value error, ..."; drop that noise.
  return msg.replace(/^Value error,\s*/i, "");
}

/** Turn any FastAPI-style error body into a readable message plus status and code. */
export function toApiError(status: number, body: unknown, fallback?: string): ApiError {
  const generic =
    fallback ||
    (status === 0
      ? "Can't reach the server. Check your connection and try again."
      : status >= 500
        ? "The server had a problem handling this request. Try again in a moment."
        : status === 429
          ? "Too many requests. Wait a moment and try again."
          : `Request failed (HTTP ${status}).`);
  if (!body || typeof body !== "object") return new ApiError(generic, status);
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string" && detail.trim()) return new ApiError(detail, status);
  if (Array.isArray(detail)) {
    const msgs = (detail as ValidationItem[])
      .map((d) => {
        if (!d || typeof d !== "object") return "";
        const field = humanField(d.loc);
        const msg = cleanMsg(String(d.msg ?? "is invalid"));
        return field ? `${field}: ${msg}` : msg;
      })
      .filter(Boolean);
    return new ApiError(msgs.length ? msgs.join(" · ") : generic, status, "validation_error");
  }
  if (detail && typeof detail === "object") {
    const d = detail as { code?: unknown; message?: unknown };
    const code = typeof d.code === "string" ? d.code : null;
    const message = typeof d.message === "string" && d.message ? d.message : generic;
    return new ApiError(message, status, code);
  }
  return new ApiError(generic, status);
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Something went wrong.";
}

export type ApiOptions = {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  /** When false, 401 / mfa_setup_required are thrown to the caller instead of redirecting. */
  redirectOn401?: boolean;
  signal?: AbortSignal;
};

function currentPath(): string {
  if (typeof window === "undefined") return "/";
  return window.location.pathname + window.location.search;
}

/** Send the browser to the main app's sign-in page, remembering where it was (paths include /admin). */
export function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  const next = currentPath();
  window.location.href = `/login?next=${encodeURIComponent(next.startsWith("/admin") ? next : "/admin")}`;
}

/** Administrators must enable two-factor authentication in the main app's settings first. */
export function redirectToMfaSetup(): void {
  if (typeof window === "undefined") return;
  window.location.href = "/settings?admin=1&next=/admin";
}

/** Fetch `/api/...` and return parsed JSON. Throws ApiError on any non-2xx response. */
export async function api<T = unknown>(path: string, opts: ApiOptions = {}): Promise<T> {
  const { method = opts.body !== undefined ? "POST" : "GET", body, redirectOn401 = true, signal } = opts;
  const url = path.startsWith("/api/") ? path : `/api${path.startsWith("/") ? "" : "/"}${path}`;
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      cache: "no-store",
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw toApiError(0, null);
  }

  let data: unknown = null;
  const text = res.status === 204 ? "" : await res.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const err = toApiError(res.status, data);
    if (res.status === 401 && redirectOn401) {
      redirectToLogin();
      // The page is navigating away; never settle so no error flashes on screen.
      return new Promise<T>(() => {});
    }
    if (res.status === 403 && err.code === "mfa_setup_required" && redirectOn401) {
      redirectToMfaSetup();
      return new Promise<T>(() => {});
    }
    throw err;
  }
  return data as T;
}
