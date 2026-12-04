// SPDX-License-Identifier: AGPL-3.0-or-later

/** Base class for every error thrown by the SDK. */
export class VireloError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "VireloError";
  }
}

/** The server could not be reached (DNS, refused connection, TLS, timeout). */
export class APIConnectionError extends VireloError {
  constructor(message: string) {
    super(message);
    this.name = "APIConnectionError";
  }
}

/** A non-2xx answer. `message` is the server's `detail`; `code` is set when the API gives one. */
export class APIError extends VireloError {
  readonly status: number;
  readonly code: string | null;
  readonly body: unknown;

  constructor(message: string, status: number, code: string | null = null, body: unknown = null) {
    super(message);
    this.name = "APIError";
    this.status = status;
    this.code = code;
    this.body = body;
  }

  /** 404: missing, or in a workspace you are not a member of. */
  get isNotFound(): boolean {
    return this.status === 404;
  }

  /** 429: a rate limit or local quota. */
  get isRateLimited(): boolean {
    return this.status === 429;
  }
}

type ValidationItem = { msg?: unknown; loc?: unknown[] };

/** Build an APIError from a status and a parsed (or unparsable) body. */
export function errorFromBody(status: number, body: unknown): APIError {
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  if (typeof detail === "string" && detail) return new APIError(detail, status, null, body);
  if (Array.isArray(detail)) {
    const msg = (detail as ValidationItem[])
      .map((d) => {
        const loc = (d.loc ?? []).filter((x) => x !== "body" && x !== "query" && x !== "path");
        return (loc.length ? `${String(loc[loc.length - 1])}: ` : "") + String(d.msg ?? "is invalid");
      })
      .join("; ");
    return new APIError(msg || `HTTP ${status}`, status, "validation_error", body);
  }
  if (detail && typeof detail === "object") {
    const d = detail as { code?: unknown; message?: unknown };
    const code = typeof d.code === "string" ? d.code : null;
    const message = typeof d.message === "string" && d.message ? d.message : (code ?? `HTTP ${status}`);
    return new APIError(message, status, code, body);
  }
  return new APIError(`HTTP ${status}`, status, null, body);
}
