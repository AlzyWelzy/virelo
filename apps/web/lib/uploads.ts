// SPDX-License-Identifier: AGPL-3.0-or-later
// File uploads to a workspace: direct multipart for small files, chunked and resumable for large ones.
// XHR (not fetch) is used for the request bodies so the UI can show upload progress.

import { api, ApiError, redirectToLogin, toApiError } from "./api";
import type { Asset, Upload } from "./types";

/** Server limit for a single multipart upload (routers/assets.py DIRECT_MAX). */
export const DIRECT_MAX = 64 * 1024 * 1024;

const RESUME_PREFIX = "virelo.upload.";
const PART_RETRIES = 3;

function abortError(): DOMException {
  return new DOMException("The upload was cancelled.", "AbortError");
}

export function isAbort(e: unknown): boolean {
  return e instanceof DOMException && e.name === "AbortError";
}

/** Send a body with XHR and parse the JSON reply the same way `api()` does. */
function send<T>(
  method: "POST" | "PUT",
  url: string,
  body: XMLHttpRequestBodyInit,
  opts: { signal?: AbortSignal; onProgress?: (loaded: number) => void; contentType?: string } = {},
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (opts.signal?.aborted) {
      reject(abortError());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.setRequestHeader("Accept", "application/json");
    if (opts.contentType) xhr.setRequestHeader("Content-Type", opts.contentType);
    const onAbort = () => xhr.abort();
    opts.signal?.addEventListener("abort", onAbort, { once: true });
    const done = () => opts.signal?.removeEventListener("abort", onAbort);
    if (opts.onProgress) {
      const cb = opts.onProgress;
      xhr.upload.onprogress = (e) => cb(e.loaded);
    }
    xhr.onload = () => {
      done();
      let data: unknown = null;
      if (xhr.responseText) {
        try {
          data = JSON.parse(xhr.responseText);
        } catch {
          data = null;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as T);
        return;
      }
      const err = toApiError(xhr.status, data);
      if (xhr.status === 401) {
        redirectToLogin(err.code === "mfa_required");
        return; // navigating away: never settle
      }
      reject(err);
    };
    xhr.onerror = () => {
      done();
      reject(toApiError(0, null));
    };
    xhr.onabort = () => {
      done();
      reject(abortError());
    };
    xhr.send(body);
  });
}

/* ------------------------------------------------------------------ resume bookkeeping */

function resumeKey(workspaceId: string, file: File): string {
  return `${RESUME_PREFIX}${workspaceId}:${file.name}:${file.size}:${file.lastModified}`;
}

function readResume(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeResume(key: string, id: string | null) {
  try {
    if (id) window.localStorage.setItem(key, id);
    else window.localStorage.removeItem(key);
  } catch {
    /* private mode: resume just won't survive a reload */
  }
}

/* ------------------------------------------------------------------ public API */

export type UploadOptions = {
  signal?: AbortSignal;
  /** Bytes of this file confirmed sent so far (monotonic within one attempt). */
  onProgress?: (loaded: number) => void;
  /** Called with the chunked-upload id once it is known, so a cancel can delete it. */
  onUploadId?: (id: string) => void;
};

/**
 * Upload one file as a workspace asset. Files up to 64 MB go in one multipart request; larger files are sent in
 * parts, one after another. A chunked upload interrupted by an error, a reload or a navigation resumes when the
 * same file is uploaded again: the server is asked which parts it already has and those are skipped.
 */
export async function uploadFile(workspaceId: string, file: File, opts: UploadOptions = {}): Promise<Asset> {
  if (file.size === 0) throw new ApiError("Empty files can't be uploaded.", 400);
  if (file.size <= DIRECT_MAX) {
    const form = new FormData();
    form.append("file", file, file.name);
    return send<Asset>("POST", `/api/workspaces/${workspaceId}/assets`, form, {
      signal: opts.signal,
      onProgress: opts.onProgress ? (loaded) => opts.onProgress?.(Math.min(loaded, file.size)) : undefined,
    });
  }
  return chunkedUpload(workspaceId, file, opts);
}

async function chunkedUpload(workspaceId: string, file: File, opts: UploadOptions): Promise<Asset> {
  const { signal } = opts;
  const key = resumeKey(workspaceId, file);
  let up: Upload | null = null;

  const stored = readResume(key);
  if (stored) {
    try {
      const existing = await api<Upload>(`/uploads/${stored}`, { signal });
      if (existing.size_bytes === file.size) up = existing;
    } catch (e) {
      if (isAbort(e)) throw e;
      /* gone or expired: start over */
    }
    if (!up) writeResume(key, null);
  }
  if (!up) {
    up = await api<Upload>(`/workspaces/${workspaceId}/uploads`, {
      body: { name: file.name, size_bytes: file.size, mime: file.type || "application/octet-stream" },
      signal,
    });
    writeResume(key, up.id);
  }
  const uploadId = up.id;
  opts.onUploadId?.(uploadId);

  for (let attempt = 0; ; attempt++) {
    const have = new Set(up.parts_received);
    const partBytes = (n: number) => Math.min(up!.part_size, file.size - (n - 1) * up!.part_size);
    let sent = 0;
    for (const n of have) sent += partBytes(n);
    opts.onProgress?.(sent);

    for (let n = 1; n <= up.part_count; n++) {
      if (have.has(n)) continue;
      const start = (n - 1) * up.part_size;
      const blob = file.slice(start, start + partBytes(n));
      const base = sent;
      for (let tryNo = 1; ; tryNo++) {
        try {
          up = await send<Upload>("PUT", `/api/uploads/${uploadId}/parts/${n}`, blob, {
            signal,
            contentType: "application/octet-stream",
            onProgress: (loaded) => opts.onProgress?.(base + Math.min(loaded, blob.size)),
          });
          break;
        } catch (e) {
          const transient = e instanceof ApiError && (e.status === 0 || e.status >= 500 || e.status === 429);
          if (!transient || tryNo >= PART_RETRIES) throw e;
          await sleep(1000 * 2 ** (tryNo - 1), signal);
        }
      }
      sent = base + blob.size;
      opts.onProgress?.(sent);
    }

    try {
      const asset = await api<Asset>(`/uploads/${uploadId}/complete`, { method: "POST", signal });
      writeResume(key, null);
      return asset;
    } catch (e) {
      // Some part never landed: ask again which parts the server has and send the rest.
      if (e instanceof ApiError && e.status === 409 && e.code === "parts_missing" && attempt < 2) {
        up = await api<Upload>(`/uploads/${uploadId}`, { signal });
        continue;
      }
      throw e;
    }
  }
}

/** Abort a chunked upload on the server and forget its resume position. Errors are swallowed. */
export async function discardUpload(workspaceId: string, file: File, uploadId: string | null): Promise<void> {
  const key = resumeKey(workspaceId, file);
  const id = uploadId ?? readResume(key);
  writeResume(key, null);
  if (!id) return;
  try {
    await api(`/uploads/${id}`, { method: "DELETE" });
  } catch {
    /* already gone */
  }
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    const t = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(t);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}
