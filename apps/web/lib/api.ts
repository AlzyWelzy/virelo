// SPDX-License-Identifier: AGPL-3.0-or-later
// Same-origin JSON client for the Virelo API. Auth is an HttpOnly session cookie set by the API.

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
  /** When false, a 401 is thrown to the caller instead of redirecting to the sign-in page. */
  redirectOn401?: boolean;
  signal?: AbortSignal;
};

function currentPath(): string {
  if (typeof window === "undefined") return "/";
  return window.location.pathname + window.location.search;
}

/** Send the browser to the sign-in page, remembering where it was. */
export function redirectToLogin(mfa = false): void {
  if (typeof window === "undefined") return;
  const next = currentPath();
  const params = new URLSearchParams();
  if (mfa) params.set("step", "mfa");
  if (next && next !== "/" && !next.startsWith("/login")) params.set("next", next);
  const qs = params.toString();
  window.location.href = `/login${qs ? `?${qs}` : ""}`;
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
      redirectToLogin(err.code === "mfa_required");
      // The page is navigating away; never settle so no error flashes on screen.
      return new Promise<T>(() => {});
    }
    throw err;
  }
  return data as T;
}

/**
 * Only allow same-origin relative paths as post-login destinations; mirrors the API's safe_next().
 * Browsers drop tab / CR / LF inside URLs and read a backslash as "/", so "/<TAB>/evil.example" would
 * become "//evil.example": any control character or backslash is refused outright.
 */
export function safeNext(next: string | null | undefined, fallback = "/"): string {
  if (!next || next.length > 500) return fallback;
  for (let i = 0; i < next.length; i++) {
    const c = next.charCodeAt(i);
    if (c < 0x20 || c === 0x7f || c === 0x5c) return fallback;
  }
  const value = next.trim();
  if (!value.startsWith("/") || value.startsWith("//")) return fallback;
  try {
    // A path resolves against any base without changing its origin; anything with a scheme or host doesn't.
    if (new URL(value, "https://virelo.invalid").origin !== "https://virelo.invalid") return fallback;
  } catch {
    return fallback;
  }
  return value;
}

/** Paths served by other apps behind the same proxy need a full page load. */
export function isExternalAppPath(path: string): boolean {
  return /^\/(admin|ops)(\/|$|\?)/.test(path);
}
