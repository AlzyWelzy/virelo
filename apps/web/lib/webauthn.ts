// SPDX-License-Identifier: AGPL-3.0-or-later
// Passkeys in the browser: convert the API's JSON options to what navigator.credentials expects and the
// resulting credential back to JSON (base64url). Uses the browser's own JSON helpers when present.

export function passkeysSupported(): boolean {
  return typeof window !== "undefined" && typeof window.PublicKeyCredential === "function" && !!navigator.credentials;
}

function fromB64u(s: string): ArrayBuffer {
  const b64 = s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out.buffer;
}

function toB64u(buf: ArrayBuffer | ArrayBufferView | null | undefined): string | undefined {
  if (!buf) return undefined;
  const bytes = buf instanceof ArrayBuffer ? new Uint8Array(buf) : new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

type Descriptor = { id: string; type: string; transports?: string[] };
type JsonCreation = Record<string, unknown> & {
  challenge: string;
  user: { id: string; name: string; displayName: string };
  excludeCredentials?: Descriptor[];
};
type JsonRequest = Record<string, unknown> & { challenge: string; allowCredentials?: Descriptor[] };

function descriptors(list: Descriptor[] | undefined): PublicKeyCredentialDescriptor[] | undefined {
  return list?.map((d) => ({ type: "public-key", id: fromB64u(d.id), transports: d.transports as AuthenticatorTransport[] | undefined }));
}

function creationOptions(o: JsonCreation): PublicKeyCredentialCreationOptions {
  return {
    ...(o as unknown as PublicKeyCredentialCreationOptions),
    challenge: fromB64u(o.challenge),
    user: { ...o.user, id: fromB64u(o.user.id) },
    excludeCredentials: descriptors(o.excludeCredentials),
  };
}

function requestOptions(o: JsonRequest): PublicKeyCredentialRequestOptions {
  return {
    ...(o as unknown as PublicKeyCredentialRequestOptions),
    challenge: fromB64u(o.challenge),
    allowCredentials: descriptors(o.allowCredentials),
  };
}

type CredentialJson = Record<string, unknown>;

function credentialToJson(c: PublicKeyCredential): CredentialJson {
  // Through unknown: newer DOM types declare toJSON() with their own result type.
  const withJson = c as unknown as { toJSON?: () => CredentialJson };
  if (typeof withJson.toJSON === "function") {
    try {
      return withJson.toJSON();
    } catch {
      /* some password managers' credentials throw; fall through */
    }
  }
  const r = c.response as AuthenticatorAttestationResponse & AuthenticatorAssertionResponse;
  const response: Record<string, unknown> = { clientDataJSON: toB64u(r.clientDataJSON) };
  if ("attestationObject" in r && r.attestationObject) {
    response.attestationObject = toB64u(r.attestationObject);
    if (typeof r.getTransports === "function") response.transports = r.getTransports();
  } else {
    response.authenticatorData = toB64u(r.authenticatorData);
    response.signature = toB64u(r.signature);
    if (r.userHandle) response.userHandle = toB64u(r.userHandle);
  }
  return {
    id: c.id,
    rawId: toB64u(c.rawId),
    type: c.type,
    response,
    clientExtensionResults: c.getClientExtensionResults?.() ?? {},
    authenticatorAttachment: c.authenticatorAttachment ?? undefined,
  };
}

/** Readable message for the errors browsers throw from WebAuthn calls. */
export function webauthnErrorMessage(e: unknown): string {
  if (e instanceof DOMException) {
    if (e.name === "NotAllowedError") return "The passkey request was cancelled or timed out.";
    if (e.name === "InvalidStateError") return "This passkey is already registered for your account.";
    if (e.name === "SecurityError") return "Passkeys only work on this installation's public address over HTTPS.";
    if (e.name === "NotSupportedError") return "This browser or device can't create a passkey here.";
  }
  return e instanceof Error ? e.message : "The passkey request failed.";
}

export async function createPasskey(options: JsonCreation): Promise<CredentialJson> {
  const cred = (await navigator.credentials.create({ publicKey: creationOptions(options) })) as PublicKeyCredential | null;
  if (!cred) throw new Error("No passkey was created.");
  return credentialToJson(cred);
}

export async function getPasskey(options: JsonRequest): Promise<CredentialJson> {
  const cred = (await navigator.credentials.get({ publicKey: requestOptions(options) })) as PublicKeyCredential | null;
  if (!cred) throw new Error("No passkey was selected.");
  return credentialToJson(cred);
}

export type { JsonCreation as PasskeyCreationOptions, JsonRequest as PasskeyRequestOptions };
