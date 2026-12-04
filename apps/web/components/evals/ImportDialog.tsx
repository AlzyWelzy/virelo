// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { errorMessage, redirectToLogin, toApiError } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { Alert, Dialog, Field, SubmitButton } from "../ui";

const MAX_BYTES = 5 * 1024 * 1024;

type LineError = { line: number; error: string };

class ImportError extends Error {
  lines: LineError[];
  constructor(message: string, lines: LineError[]) {
    super(message);
    this.lines = lines;
  }
}

/** POST the JSONL; unlike `api()`, keeps the per-line errors the server returns for invalid files. */
async function postImport(datasetId: string, jsonl: string, replace: boolean): Promise<{ imported: number }> {
  let res: Response;
  try {
    res = await fetch(`/api/evals/datasets/${datasetId}/import`, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ jsonl, replace }),
      cache: "no-store",
    });
  } catch {
    throw toApiError(0, null);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (res.ok) return data as { imported: number };
  const err = toApiError(res.status, data);
  if (res.status === 401) redirectToLogin(err.code === "mfa_required");
  const detail = (data as { detail?: { errors?: LineError[] } } | null)?.detail;
  if (detail && typeof detail === "object" && Array.isArray(detail.errors)) throw new ImportError(err.message, detail.errors);
  throw err;
}

export function ImportDialog({ open, datasetId, datasetName, onClose, onImported }: {
  open: boolean;
  datasetId: string;
  datasetName: string;
  onClose: () => void;
  onImported: (n: number, replaced: boolean) => void;
}) {
  const [text, setText] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lines, setLines] = useState<LineError[]>([]);

  useEffect(() => {
    if (!open) return;
    setText("");
    setFileName(null);
    setReplace(false);
    setBusy(false);
    setError(null);
    setLines([]);
  }, [open]);

  const pick = async (f: File | undefined) => {
    setError(null);
    setLines([]);
    if (!f) return;
    if (f.size > MAX_BYTES) {
      setError(`${f.name} is ${formatBytes(f.size)}; the limit is ${formatBytes(MAX_BYTES)}.`);
      return;
    }
    setFileName(f.name);
    setText(await f.text());
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!text.trim()) return;
    if (new Blob([text]).size > MAX_BYTES) {
      setError(`The text is larger than ${formatBytes(MAX_BYTES)}.`);
      return;
    }
    setBusy(true);
    setError(null);
    setLines([]);
    try {
      const r = await postImport(datasetId, text, replace);
      onImported(r.imported, replace);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      if (err instanceof ImportError) setLines(err.lines);
    } finally {
      setBusy(false);
    }
  };

  const count = text.split("\n").filter((l) => l.trim()).length;

  return (
    <Dialog
      open={open}
      onClose={() => !busy && onClose()}
      wide
      title={`Import cases into ${datasetName}`}
      description={
        <>
          JSON Lines: one object per line with <code>input</code> and optional <code>expected</code>, <code>rubric</code>,{" "}
          <code>checks</code> and <code>tags</code>. Nothing is imported if any line is invalid.
        </>
      }
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        <Field label="File" htmlFor="imp-file" hint={fileName ? `Loaded ${fileName}. You can still edit the text below.` : "A .jsonl file up to 5 MB, or paste below."}>
          <input id="imp-file" type="file" accept=".jsonl,.ndjson,.json,application/x-ndjson,application/json,text/plain" className="input" onChange={(e) => void pick(e.target.files?.[0])} />
        </Field>
        <Field label="JSONL" htmlFor="imp-text" hint={count ? `${count} non-empty line${count === 1 ? "" : "s"}` : undefined}>
          <textarea
            id="imp-text"
            className="textarea min-h-40 font-mono text-xs"
            spellCheck={false}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={'{"input": "What is 2 + 2?", "expected": "4", "tags": ["math"]}\n{"input": "Name the capital of France.", "checks": [{"type": "regex", "pattern": "(?i)paris"}]}'}
          />
        </Field>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
          Replace the existing cases (results of earlier runs keep their copy of each case)
        </label>
        {error ? (
          <Alert kind="danger" title={lines.length ? error : undefined}>
            {lines.length ? (
              <ul className="scroll-thin max-h-40 list-none overflow-auto p-0">
                {lines.map((l) => (
                  <li key={l.line}>
                    Line {l.line}: {l.error}
                  </li>
                ))}
              </ul>
            ) : (
              error
            )}
          </Alert>
        ) : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!text.trim()}>
            Import
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}
