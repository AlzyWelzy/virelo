// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Background processes (dev servers, watchers) and the ports they open, for the IDE's bottom panel.
// A port is opened on the developer's own computer with `virelo preview` (docs/PREVIEWS.md).

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { inSession, previewCommand, processState, type CodeProject, type ListeningPort, type Process, type ProcessLog } from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { IconRefresh, IconStop } from "../icons";
import { Alert, CopyButton, SubmitButton } from "../ui";

const POLL_MS = 4000;
const LOG_POLL_MS = 2000;

function StateBadge({ p }: { p: Process }) {
  const s = processState(p);
  const tone = p.running ? "text-[var(--success)]" : p.exit_code && !p.stopped ? "text-[var(--danger)]" : "text-muted";
  return <span className={`shrink-0 text-xs ${tone}`}>{s}</span>;
}

export function ProcessesPanel({ project, session, writable, visible }: { project: CodeProject; session: string | null; writable: boolean; visible: boolean }) {
  const [procs, setProcs] = useState<Process[] | null>(null);
  const [ports, setPorts] = useState<ListeningPort[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [command, setCommand] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const base = `/code/projects/${project.id}`;
  const policyOff = project.settings.command_policy === "off";

  const load = useCallback(async () => {
    try {
      const [p, o] = await Promise.all([api<Process[]>(inSession(`${base}/processes`, session)), api<ListeningPort[]>(inSession(`${base}/ports`, session))]);
      setProcs(p);
      setPorts(o);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [base, session]);

  useEffect(() => {
    if (!visible) return;
    void load();
    // Not while the tab is in the background: polling counts as sandbox activity and would keep it running.
    const t = window.setInterval(() => !document.hidden && void load(), POLL_MS);
    return () => window.clearInterval(t);
  }, [load, visible]);

  const start = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setStartError(null);
    try {
      const p = await api<Process>(inSession(`${base}/processes`, session), { body: { command, ...(name.trim() ? { name: name.trim() } : {}) } });
      setCommand("");
      setName("");
      setSelected(p.id);
      await load();
    } catch (err) {
      setStartError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const current = procs?.find((p) => p.id === selected) ?? null;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2 p-2">
      {writable && !policyOff ? (
        <form onSubmit={start} className="flex flex-wrap gap-2" aria-label="Start a background process">
          <label htmlFor="proc-cmd" className="sr-only">
            Command
          </label>
          <input id="proc-cmd" className="input h-8 min-w-48 flex-1 font-mono text-sm" placeholder="e.g. npm run dev -- --port 3000" value={command} onChange={(e) => setCommand(e.target.value)} />
          <label htmlFor="proc-name" className="sr-only">
            Name
          </label>
          <input id="proc-name" className="input h-8 w-32 text-sm" placeholder="Name (optional)" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
          <SubmitButton busy={busy} disabled={!command.trim()} className="btn btn-primary btn-sm">
            Start
          </SubmitButton>
        </form>
      ) : (
        <p className="text-sm text-muted">{policyOff ? "Running commands is switched off for this project." : "Viewers can see processes and ports but not start or stop them."}</p>
      )}
      {startError ? <Alert kind="danger">{startError}</Alert> : null}
      {error ? <Alert kind="danger">{error}</Alert> : null}
      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-auto md:flex-row md:overflow-visible">
        <div className="flex w-full min-w-0 shrink-0 flex-col gap-2 md:w-80 md:overflow-auto">
          <section aria-labelledby="procs-h">
            <div className="flex items-center justify-between">
              <h3 id="procs-h" className="text-xs font-semibold uppercase tracking-wide text-muted">
                Processes
              </h3>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => void load()} aria-label="Refresh processes and ports">
                <IconRefresh size={14} />
              </button>
            </div>
            {procs === null ? (
              <p className="text-sm text-muted">Loading…</p>
            ) : procs.length === 0 ? (
              <p className="text-sm text-muted">Nothing running. Start a dev server or a watcher above; it keeps running after you leave.</p>
            ) : (
              <ul className="divide-y divide-border text-sm">
                {procs.map((p) => (
                  <li key={p.id}>
                    <button type="button" className={`flex w-full items-baseline gap-2 rounded px-1.5 py-1 text-left hover:bg-surface-2 ${selected === p.id ? "bg-surface-3" : ""}`} onClick={() => setSelected(p.id)} aria-pressed={selected === p.id}>
                      <span className="min-w-0 flex-1 truncate" title={p.command}>
                        {p.name}
                      </span>
                      <StateBadge p={p} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section aria-labelledby="ports-h">
            <h3 id="ports-h" className="text-xs font-semibold uppercase tracking-wide text-muted">
              Ports
            </h3>
            {ports.length === 0 ? (
              <p className="text-sm text-muted">Nothing listens on a port in the sandbox.</p>
            ) : (
              <ul className="divide-y divide-border text-sm">
                {ports.map((o) => (
                  <li key={o.port} className="flex flex-col gap-1 py-1.5">
                    <div className="flex items-baseline gap-2">
                      <code className="font-semibold">{o.port}</code>
                      <span className="min-w-0 flex-1 truncate text-xs text-muted">
                        {o.process ? o.process.name : "started outside Virelo's process list"} · {o.addresses.join(", ")}
                      </span>
                    </div>
                    {!o.reachable ? (
                      <span className="text-xs text-[var(--warning)]">Listens on another address only: bind it to 0.0.0.0 or 127.0.0.1 to open it.</span>
                    ) : writable && !policyOff ? (
                      <div className="flex items-center gap-1">
                        <code className="min-w-0 flex-1 truncate rounded bg-[var(--code-bg)] px-1.5 py-0.5 text-xs" title={previewCommand(project.id, o.port, session)}>
                          {previewCommand(project.id, o.port, session)}
                        </code>
                        <CopyButton text={previewCommand(project.id, o.port, session)} label={`Copy the preview command for port ${o.port}`} iconOnly />
                      </div>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
            {ports.length > 0 && writable && !policyOff ? <p className="mt-1 text-xs text-muted">Run the command on your computer (Virelo's Python CLI), then open http://127.0.0.1:PORT.</p> : null}
          </section>
        </div>
        <div className="min-h-40 min-w-0 flex-1">
          {current ? <ProcessOutput base={base} session={session} proc={current} writable={writable} visible={visible} onChange={load} /> : <p className="p-2 text-sm text-muted">{procs?.length ? "Choose a process to see its output." : ""}</p>}
        </div>
      </div>
    </div>
  );
}

function ProcessOutput({ base, session, proc, writable, visible, onChange }: { base: string; session: string | null; proc: Process; writable: boolean; visible: boolean; onChange: () => Promise<void> }) {
  const [log, setLog] = useState<ProcessLog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const pre = useRef<HTMLPreElement>(null);
  const atBottom = useRef(true);

  const fetchLog = useCallback(async () => {
    try {
      setLog(await api<ProcessLog>(inSession(`${base}/processes/${proc.id}/log?tail=131072`, session)));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [base, proc.id, session]);

  useEffect(() => {
    setLog(null);
    atBottom.current = true;
  }, [proc.id]);

  useEffect(() => {
    if (!visible) return;
    void fetchLog();
    if (!proc.running) return;
    const t = window.setInterval(() => !document.hidden && void fetchLog(), LOG_POLL_MS);
    return () => window.clearInterval(t);
  }, [fetchLog, proc.running, visible]);

  useEffect(() => {
    const el = pre.current;
    if (el && atBottom.current) el.scrollTop = el.scrollHeight;
  }, [log]);

  const stop = async () => {
    setStopping(true);
    try {
      await api(inSession(`${base}/processes/${proc.id}/stop`, session), { method: "POST" });
      await onChange();
      await fetchLog();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setStopping(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-1">
      <div className="flex items-center gap-2 text-xs">
        <code className="min-w-0 flex-1 truncate" title={proc.command}>
          $ {proc.command}
        </code>
        <span className="shrink-0 text-muted">
          {processState(proc)} · started {relativeTime(proc.started_at)}
        </span>
        {writable && proc.running ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => void stop()} disabled={stopping}>
            <IconStop size={14} /> {stopping ? "Stopping…" : "Stop"}
          </button>
        ) : null}
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      <pre
        ref={pre}
        onScroll={(e) => {
          const el = e.currentTarget;
          atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
        className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap rounded-md bg-[var(--code-bg)] p-2 font-mono text-xs"
        aria-label={`Output of ${proc.name}`}
        aria-live="off"
      >
        {log === null ? "Loading…" : (log.truncated ? "[earlier output omitted]\n" : "") + (log.log || "(no output yet)")}
      </pre>
    </div>
  );
}
