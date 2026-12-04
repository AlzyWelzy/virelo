// SPDX-License-Identifier: AGPL-3.0-or-later
// Minimal text/event-stream parser over a fetch body.

export interface SSEMessage {
  data: string;
  id?: string;
  event?: string;
}

export class SSEParser {
  private data: string[] = [];
  private id: string | undefined;
  private event: string | undefined;

  /** Feed one line (without its newline). Returns a message when a blank line completes one. */
  line(raw: string): SSEMessage | null {
    const line = raw.endsWith("\r") ? raw.slice(0, -1) : raw;
    if (line === "") {
      if (this.data.length === 0) {
        this.id = this.event = undefined;
        return null;
      }
      const msg: SSEMessage = { data: this.data.join("\n") };
      if (this.id !== undefined) msg.id = this.id;
      if (this.event !== undefined) msg.event = this.event;
      this.data = [];
      this.id = this.event = undefined;
      return msg;
    }
    if (line.startsWith(":")) return null;
    const i = line.indexOf(":");
    const field = i < 0 ? line : line.slice(0, i);
    let value = i < 0 ? "" : line.slice(i + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") this.data.push(value);
    else if (field === "id") this.id = value;
    else if (field === "event") this.event = value;
    return null;
  }
}

/** Yield SSE messages from a byte stream. */
export async function* readSSE(body: ReadableStream<Uint8Array>): AsyncGenerator<SSEMessage> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const parser = new SSEParser();
  let buf = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const msg = parser.line(buf.slice(0, nl));
        buf = buf.slice(nl + 1);
        if (msg) yield msg;
      }
    }
    buf += decoder.decode();
    for (const line of [...buf.split("\n"), ""]) {
      const msg = parser.line(line);
      if (msg) yield msg;
    }
  } finally {
    reader.releaseLock();
  }
}
