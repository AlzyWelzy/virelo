// SPDX-License-Identifier: AGPL-3.0-or-later
// Virelo TypeScript SDK: a typed, dependency-free client for the Virelo API.

export {
  Virelo,
  Virelo as default,
  ChatStream,
  DIRECT_UPLOAD_MAX,
  VERSION,
  backoffMs,
  type ClientOptions,
  type FileInput,
  type RequestOptions,
  type UploadOptions,
} from "./client.ts";
export { APIConnectionError, APIError, VireloError, errorFromBody } from "./errors.ts";
export { SSEParser, readSSE, type SSEMessage } from "./sse.ts";
export {
  DEFAULT_TOLERANCE_SEC,
  SIGNATURE_HEADER,
  WebhookSignatureError,
  computeSignature,
  constructWebhookEvent,
  verifyWebhookSignature,
} from "./webhooks.ts";
export type * from "./types.ts";
