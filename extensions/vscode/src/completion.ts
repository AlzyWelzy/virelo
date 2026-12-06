// SPDX-License-Identifier: AGPL-3.0-or-later
// What to ask the server for at the cursor, and what to show of its answer. No VS Code imports, so this is
// tested with plain Node (test/completion.test.ts).

export const PREFIX_CHARS = 8_000;
export const SUFFIX_CHARS = 2_000;
export const CONTEXT_CHARS = 4_000;

export interface ContextFile {
  path: string;
  text: string;
  languageId?: string;
}

export interface CompletionRequest {
  model: string;
  prefix: string;
  suffix: string;
  path: string;
  language: string;
  context: ContextFile[];
  max_lines: number;
  max_tokens: number;
  temperature: number;
}

export interface Position {
  text: string; // the whole document
  offset: number; // the cursor
  path: string; // relative to the workspace when possible
  languageId: string;
}

// The rest of the line after the cursor may only hold what typically closes the code being typed.
const CLOSERS = /^[\s)\]}>"'`;:,.]*$/;

/** Whether a suggestion makes sense here: not in the middle of a word or of other code. */
export function shouldComplete(p: Position): boolean {
  const before = lineBefore(p);
  const after = lineAfter(p);
  if (!CLOSERS.test(after)) return false;
  // Right after a letter or digit with nothing typed yet on a new line is fine; in the middle of a word is not.
  if (/\w$/.test(before) && /^\w/.test(after)) return false;
  return true;
}

export function lineBefore(p: Position): string {
  const start = p.text.lastIndexOf("\n", p.offset - 1) + 1;
  return p.text.slice(start, p.offset);
}

export function lineAfter(p: Position): string {
  const end = p.text.indexOf("\n", p.offset);
  return p.text.slice(p.offset, end < 0 ? p.text.length : end);
}

/** Multi-line on an empty line, or right after a line that opens a block; otherwise finish this line. */
export function isMultiline(p: Position): boolean {
  const before = lineBefore(p);
  if (lineAfter(p).trim() !== "") return false;
  return before.trim() === "";
}

export function buildRequest(
  p: Position,
  others: ContextFile[],
  opts: { model: string; maxLines: number; contextFiles: number },
): CompletionRequest {
  const multiline = isMultiline(p);
  const maxLines = multiline ? Math.max(1, opts.maxLines) : 1;
  return {
    model: opts.model,
    prefix: p.text.slice(Math.max(0, p.offset - PREFIX_CHARS), p.offset),
    suffix: p.text.slice(p.offset, p.offset + SUFFIX_CHARS),
    path: p.path,
    language: p.languageId,
    context: pickContext(others, p, opts.contextFiles),
    max_lines: maxLines,
    max_tokens: multiline ? Math.min(512, 48 * maxLines) : 64,
    temperature: 0,
  };
}

/** Other open files worth showing the model: same language first, the current file never, each clipped. */
export function pickContext(files: ContextFile[], p: Position, limit: number): ContextFile[] {
  if (limit <= 0) return [];
  const seen = new Set<string>([p.path]);
  const ranked = [...files].sort(
    (a, b) => Number(b.languageId === p.languageId) - Number(a.languageId === p.languageId),
  );
  const out: ContextFile[] = [];
  for (const f of ranked) {
    if (seen.has(f.path) || !f.text.trim()) continue;
    seen.add(f.path);
    out.push({ path: f.path, text: f.text.slice(0, CONTEXT_CHARS) });
    if (out.length >= limit) break;
  }
  return out;
}

/** The text to show: nothing for an empty or whitespace-only answer, one line when one was asked for. */
export function cleanCompletion(completion: string, p: Position, maxLines: number): string | null {
  let text = completion.replace(/\r\n/g, "\n");
  const lines = text.split("\n");
  if (lines.length > maxLines) text = lines.slice(0, maxLines).join("\n");
  text = text.replace(/[ \t]+$/gm, "").replace(/\n+$/, "");
  if (!text.trim()) return null;
  // On a single line, do not repeat what already follows the cursor.
  const after = lineAfter(p).trim();
  if (maxLines === 1 && after && text.endsWith(after)) text = text.slice(0, text.length - after.length);
  return text.trim() ? text : null;
}

/** A small cache, so moving the cursor back and forth does not ask the server again. */
export class CompletionCache {
  private map = new Map<string, string | null>();
  private readonly size: number;
  constructor(size = 50) {
    this.size = size;
  }

  static key(r: CompletionRequest): string {
    return `${r.model}\u0000${r.path}\u0000${r.prefix.slice(-1500)}\u0000${r.suffix.slice(0, 300)}\u0000${r.max_lines}`;
  }

  get(k: string): string | null | undefined {
    if (!this.map.has(k)) return undefined;
    const v = this.map.get(k) as string | null;
    this.map.delete(k);
    this.map.set(k, v);
    return v;
  }

  clear(): void {
    this.map.clear();
  }

  set(k: string, v: string | null): void {
    this.map.delete(k);
    this.map.set(k, v);
    while (this.map.size > this.size) this.map.delete(this.map.keys().next().value as string);
  }
}
