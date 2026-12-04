// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { ToolApproval } from "@/lib/types";
import { RiskBadge } from "../agents/shared";
import { IconShield } from "../icons";
import { Alert } from "../ui";

const POLL_MS = 4000;

function argsText(args: unknown): string {
  if (args === null || args === undefined || args === "") return "(no arguments)";
  if (typeof args === "string") {
    try {
      return JSON.stringify(JSON.parse(args), null, 2);
    } catch {
      return args;
    }
  }
  return JSON.stringify(args, null, 2);
}

function ApprovalCard({ a, onDecided }: { a: ToolApproval; onDecided: (a: ToolApproval) => void }) {
  const [busy, setBusy] = useState<"approve" | "deny" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const decide = async (decision: "approve" | "deny") => {
    setBusy(decision);
    setError(null);
    try {
      onDecided(await api<ToolApproval>(`/approvals/${a.id}`, { body: { decision, note: note.trim() } }));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  const noteId = `appr-note-${a.id}`;
  return (
    <li className="rounded-xl border border-warning bg-warning-soft p-4" aria-labelledby={`appr-${a.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <IconShield size={16} className="text-warning" aria-hidden="true" />
        <span id={`appr-${a.id}`} className="text-sm font-semibold">
          {a.agent_name || "An agent"} wants to use <code className="font-mono">{a.tool_name}</code>
        </span>
        <RiskBadge risk={a.risk} />
      </div>
      <pre className="scroll-thin mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-surface p-2.5 font-mono text-xs">{argsText(a.args)}</pre>
      <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
        <label htmlFor={noteId} className="sr-only">
          Note for the agent (optional)
        </label>
        <input id={noteId} className="input flex-1 py-1.5 text-sm" value={note} maxLength={500} placeholder="Note for the agent (optional)" onChange={(e) => setNote(e.target.value)} disabled={busy !== null} />
        <div className="flex gap-2">
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => decide("deny")} disabled={busy !== null}>
            {busy === "deny" ? <span className="spinner" aria-hidden="true" /> : null} Deny
          </button>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => decide("approve")} disabled={busy !== null}>
            {busy === "approve" ? <span className="spinner" aria-hidden="true" /> : null} Approve
          </button>
        </div>
      </div>
      {a.expires_at ? <p className="mt-2 text-xs text-muted">If nobody decides, it is denied {relativeTime(a.expires_at)}.</p> : null}
      {error ? (
        <Alert kind="danger" className="mt-2">
          {error}
        </Alert>
      ) : null}
    </li>
  );
}

/**
 * Tool calls of the running answer that wait for a person. Loads when the stream reports `approval_required`
 * (`nudge` changes) and polls while the run is active, in case an event was missed.
 */
export function RunApprovals({ runId, nudge, onPendingChange }: { runId: string; nudge: number; onPendingChange: (n: number) => void }) {
  const [items, setItems] = useState<ToolApproval[]>([]);
  const [error, setError] = useState<string | null>(null);
  const cb = useRef(onPendingChange);
  cb.current = onPendingChange;

  const load = useCallback(async () => {
    try {
      const list = await api<ToolApproval[]>(`/runs/${runId}/approvals`);
      setItems(list);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [runId]);

  useEffect(() => {
    load();
    // The row is written by an activity right after the stream event: look again shortly.
    const t = setTimeout(load, 1200);
    return () => clearTimeout(t);
  }, [load, nudge]);
  useEffect(() => {
    const i = setInterval(load, POLL_MS);
    return () => clearInterval(i);
  }, [load]);

  const pending = items.filter((a) => a.status === "pending");
  useEffect(() => {
    cb.current(pending.length);
  }, [pending.length]);
  useEffect(() => () => cb.current(0), []);

  const decided = items.filter((a) => a.status !== "pending");
  if (!items.length && !error) return null;
  return (
    <section aria-label="Tool calls waiting for approval" className="space-y-2">
      {pending.length ? (
        <ul className="space-y-2" aria-live="polite">
          {pending.map((a) => (
            <ApprovalCard key={a.id} a={a} onDecided={(d) => setItems((l) => l.map((x) => (x.id === d.id ? { ...x, ...d } : x)))} />
          ))}
        </ul>
      ) : null}
      {decided.length ? (
        <ul className="flex flex-wrap gap-1.5 text-xs text-muted">
          {decided.map((a) => (
            <li key={a.id} className={`badge ${a.status === "approved" ? "badge-success" : a.status === "denied" ? "badge-danger" : ""}`}>
              {a.tool_name}: {a.status}
            </li>
          ))}
        </ul>
      ) : null}
      {error ? <Alert kind="warning">Couldn&apos;t check for approvals: {error}</Alert> : null}
    </section>
  );
}
