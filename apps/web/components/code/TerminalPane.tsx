// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// An xterm.js terminal attached over a same-origin WebSocket to a shell in the project's sandbox.
// The API authenticates the session cookie and checks the Origin header before it connects to sandboxd.
import "@xterm/xterm/css/xterm.css";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { useCallback, useEffect, useRef, useState } from "react";
import { IconRefresh } from "../icons";

type State = "connecting" | "open" | "closed";

export function TerminalPane({ projectId, session = null, visible }: { projectId: string; session?: string | null; visible: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  const term = useRef<Terminal | null>(null);
  const fit = useRef<FitAddon | null>(null);
  const sock = useRef<WebSocket | null>(null);
  const [state, setState] = useState<State>("connecting");
  const [message, setMessage] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  // One xterm instance for the life of the pane.
  useEffect(() => {
    if (!host.current) return;
    const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const t = new Terminal({
      fontSize: 13,
      fontFamily: 'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace',
      cursorBlink: true,
      scrollback: 5000,
      theme: dark ? { background: "#15151f", foreground: "#ececf4" } : { background: "#ffffff", foreground: "#15152a", cursor: "#15152a", selectionBackground: "#c9c2f5" },
    });
    const f = new FitAddon();
    t.loadAddon(f);
    t.open(host.current);
    term.current = t;
    fit.current = f;
    const ro = new ResizeObserver(() => {
      try {
        f.fit();
      } catch {
        /* hidden */
      }
    });
    ro.observe(host.current);
    return () => {
      ro.disconnect();
      t.dispose();
      term.current = null;
    };
  }, []);

  // (Re)connect the WebSocket.
  useEffect(() => {
    const t = term.current;
    if (!t) return;
    try {
      fit.current?.fit();
    } catch {
      /* not laid out yet */
    }
    setState("connecting");
    setMessage(null);
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const sq = session ? `&session=${encodeURIComponent(session)}` : "";
    const ws = new WebSocket(`${proto}://${window.location.host}/api/code/projects/${projectId}/terminal?cols=${t.cols}&rows=${t.rows}${sq}`);
    ws.binaryType = "arraybuffer";
    sock.current = ws;
    const enc = new TextEncoder();
    ws.onopen = () => setState("open");
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        try {
          const m = JSON.parse(ev.data) as { type?: string; message?: string };
          if (m.type === "error") {
            setMessage(m.message ?? "The terminal could not be opened.");
            return;
          }
        } catch {
          /* plain text */
        }
        t.write(ev.data);
      } else {
        t.write(new Uint8Array(ev.data as ArrayBuffer));
      }
    };
    ws.onclose = () => {
      setState("closed");
      t.write("\r\n\x1b[2m[disconnected]\x1b[0m\r\n");
    };
    const dataSub = t.onData((d) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(enc.encode(d));
    });
    const resizeSub = t.onResize(({ cols, rows }) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "resize", cols, rows }));
    });
    return () => {
      dataSub.dispose();
      resizeSub.dispose();
      ws.onclose = null;
      ws.close();
    };
  }, [projectId, session, attempt]);

  useEffect(() => {
    if (visible) {
      requestAnimationFrame(() => {
        try {
          fit.current?.fit();
        } catch {
          /* ignore */
        }
        term.current?.focus();
      });
    }
  }, [visible]);

  const reconnect = useCallback(() => setAttempt((a) => a + 1), []);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b border-border px-3 py-1 text-xs text-muted">
        <span className={`inline-block size-2 rounded-full ${state === "open" ? "bg-[var(--success)]" : state === "connecting" ? "bg-[var(--warning)]" : "bg-[var(--danger)]"}`} aria-hidden="true" />
        <span role="status">{state === "open" ? "Connected to the sandbox" : state === "connecting" ? "Starting the sandbox…" : "Disconnected"}</span>
        {message ? <span className="text-[var(--danger)]">· {message}</span> : null}
        {state === "closed" ? (
          <button type="button" className="btn btn-ghost btn-sm ml-auto" onClick={reconnect}>
            <IconRefresh size={14} /> Reconnect
          </button>
        ) : null}
      </div>
      <div ref={host} className="min-h-0 flex-1 bg-surface p-1" aria-label="Terminal" />
    </div>
  );
}
