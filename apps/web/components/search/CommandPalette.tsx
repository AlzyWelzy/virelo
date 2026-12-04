// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { relativeTime } from "@/lib/format";
import { canWrite } from "@/lib/types";
import { OPEN_SEARCH_EVENT, OPEN_SHORTCUTS_EVENT, type SearchResults } from "@/lib/workspaceui";
import { IconFlow } from "../automation/icons";
import { IconBook, IconChat, IconCode, IconFile, IconFolder, IconGauge, IconPlus, IconSearch, IconSettings, IconSparkle, IconX } from "../icons";
import { IconHome } from "./icons";

type Item = {
  id: string;
  group: string;
  title: string;
  detail?: string | null;
  icon: ReactNode;
  run: () => void;
};

const GROUP_ORDER = ["Actions", "Recent conversations", "Conversations", "Files", "Knowledge documents", "Collections", "Agents", "Automations", "Code projects"];

/** Ctrl/⌘-K: search the current workspace's conversations, files, documents and more, or jump to a page. */
export function CommandPalette() {
  const app = useApp();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResults | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);
  const listId = useId();
  const ws = app.workspace;

  const show = useCallback(() => {
    restoreRef.current = document.activeElement as HTMLElement | null;
    setOpen(true);
  }, []);
  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (open) close();
        else show();
      }
    };
    const onOpen = () => show();
    document.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_SEARCH_EVENT, onOpen);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener(OPEN_SEARCH_EVENT, onOpen);
    };
  }, [open, show, close]);

  useEffect(() => {
    const d = dialogRef.current;
    if (!d) return;
    if (open && !d.open) {
      d.showModal();
      setQuery("");
      setResults(null);
      setError(null);
      setActive(0);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
    if (!open && d.open) {
      d.close();
      restoreRef.current?.focus?.();
    }
  }, [open]);

  // Debounced search; a newer query aborts the older request.
  useEffect(() => {
    if (!open || !ws) return;
    const q = query.trim();
    if (!q) {
      setResults(null);
      setLoading(false);
      setError(null);
      return;
    }
    const ctl = new AbortController();
    setLoading(true);
    const t = setTimeout(async () => {
      try {
        const r = await api<SearchResults>(`/workspaces/${ws.id}/search?limit=6&q=${encodeURIComponent(q.slice(0, 200))}`, { signal: ctl.signal });
        setResults(r);
        setError(null);
      } catch (e) {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(errorMessage(e));
      } finally {
        if (!ctl.signal.aborted) setLoading(false);
      }
    }, 200);
    return () => {
      clearTimeout(t);
      ctl.abort();
    };
  }, [query, open, ws]);

  const go = useCallback(
    (href: string) => {
      setOpen(false);
      router.push(href);
    },
    [router],
  );

  const items = useMemo<Item[]>(() => {
    const out: Item[] = [];
    const q = query.trim().toLowerCase();
    const writable = canWrite(ws?.role);
    const actions: Item[] = [
      ...(writable ? [{ id: "a-new", group: "Actions", title: "New chat", icon: <IconPlus size={16} />, run: () => go("/") }] : []),
      ...(ws
        ? [
            { id: "a-home", group: "Actions", title: "Workspace home", icon: <IconHome size={16} />, run: () => go(`/w/${ws.id}`) },
            { id: "a-files", group: "Actions", title: "Files", icon: <IconFolder size={16} />, run: () => go(`/w/${ws.id}/files`) },
            { id: "a-knowledge", group: "Actions", title: "Knowledge", icon: <IconBook size={16} />, run: () => go(`/w/${ws.id}/knowledge`) },
            { id: "a-agents", group: "Actions", title: "Agents", icon: <IconSparkle size={16} />, run: () => go(`/w/${ws.id}/agents`) },
            { id: "a-workforce", group: "Actions", title: "Workforce", icon: <IconGauge size={16} />, run: () => go(`/w/${ws.id}/workforce`) },
            { id: "a-ws-settings", group: "Actions", title: "Workspace settings and members", icon: <IconSettings size={16} />, run: () => go(`/w/${ws.id}/settings`) },
          ]
        : []),
      { id: "a-settings", group: "Actions", title: "Account settings", icon: <IconSettings size={16} />, run: () => go("/settings") },
      {
        id: "a-keys",
        group: "Actions",
        title: "Keyboard shortcuts",
        icon: <span className="kbd text-[0.7rem]">?</span>,
        run: () => {
          setOpen(false);
          window.dispatchEvent(new Event(OPEN_SHORTCUTS_EVENT));
        },
      },
    ];
    out.push(...(q ? actions.filter((a) => a.title.toLowerCase().includes(q)) : actions));
    if (!q) {
      for (const c of app.conversations.slice(0, 5))
        out.push({ id: `rc-${c.id}`, group: "Recent conversations", title: c.title || "New conversation", detail: relativeTime(c.updated_at), icon: <IconChat size={16} />, run: () => go(`/c/${c.id}`) });
      return out;
    }
    const r = results?.results;
    if (!r || !ws) return out;
    for (const c of r.conversations ?? [])
      out.push({ id: `c-${c.id}`, group: "Conversations", title: c.title || "New conversation", detail: c.snippet ?? relativeTime(c.updated_at), icon: <IconChat size={16} />, run: () => go(`/c/${c.id}`) });
    for (const f of r.files ?? [])
      out.push({ id: `f-${f.id}`, group: "Files", title: f.name, detail: f.mime, icon: <IconFile size={16} />, run: () => go(`/w/${ws.id}/files?asset=${encodeURIComponent(f.id)}`) });
    for (const d of r.documents ?? [])
      out.push({
        id: `d-${d.id}`,
        group: "Knowledge documents",
        title: d.title,
        detail: d.status === "ready" ? d.source_url || null : d.status,
        icon: <IconBook size={16} />,
        run: () => go(`/w/${ws.id}/knowledge?c=${encodeURIComponent(d.collection_id)}&doc=${encodeURIComponent(d.id)}`),
      });
    for (const c of r.collections ?? [])
      out.push({ id: `k-${c.id}`, group: "Collections", title: c.name, detail: c.description || null, icon: <IconFolder size={16} />, run: () => go(`/w/${ws.id}/knowledge?c=${encodeURIComponent(c.id)}`) });
    for (const a of r.agents ?? [])
      out.push({ id: `g-${a.id}`, group: "Agents", title: a.name, detail: `@${a.slug}${a.enabled ? "" : " · disabled"}`, icon: <IconSparkle size={16} />, run: () => go(`/w/${ws.id}/agents?a=${encodeURIComponent(a.id)}`) });
    for (const a of r.automations ?? [])
      out.push({ id: `au-${a.id}`, group: "Automations", title: a.name, detail: a.enabled ? "Enabled" : "Disabled", icon: <IconFlow size={16} />, run: () => go(`/w/${ws.id}/automations/${a.id}`) });
    for (const p of r.projects ?? [])
      out.push({ id: `p-${p.id}`, group: "Code projects", title: p.name, icon: <IconCode size={16} />, run: () => go(`/w/${ws.id}/code/${p.id}`) });
    return out;
  }, [query, results, ws, app.conversations, go]);

  useEffect(() => setActive(0), [items.length, query]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const groups = GROUP_ORDER.map((g) => ({ g, list: items.filter((i) => i.group === g) })).filter((x) => x.list.length);
  const ordered = groups.flatMap((x) => x.list);
  const optionId = (i: number) => `${listId}-opt-${i}`;
  const q = query.trim();
  const noResults = q && !loading && results && ordered.length === 0;

  return (
    <dialog
      ref={dialogRef}
      className="dialog"
      aria-label="Search"
      style={{ width: "min(40rem, calc(100vw - 2rem))", marginTop: "10vh" }}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
      onMouseDown={(e) => {
        if (e.target === dialogRef.current) close();
      }}
    >
      {open ? (
        <div className="flex max-h-[70vh] flex-col">
          <div className="flex items-center gap-2 border-b border-border px-4">
            <IconSearch size={18} className="shrink-0 text-muted" />
            <input
              ref={inputRef}
              className="h-14 min-w-0 flex-1 border-0 bg-transparent text-base text-fg outline-none placeholder:text-subtle focus-visible:outline-none"
              placeholder={ws ? `Search ${ws.name}…` : "Search…"}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              role="combobox"
              aria-expanded={ordered.length > 0}
              aria-controls={listId}
              aria-autocomplete="list"
              aria-activedescendant={ordered.length ? optionId(active) : undefined}
              aria-label="Search conversations, files, documents and pages"
              maxLength={200}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setActive((a) => (ordered.length ? (a + 1) % ordered.length : 0));
                } else if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setActive((a) => (ordered.length ? (a - 1 + ordered.length) % ordered.length : 0));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  ordered[active]?.run();
                }
              }}
            />
            {loading ? <span className="spinner shrink-0 text-muted" aria-hidden="true" /> : null}
            <button type="button" className="icon-btn shrink-0" onClick={close} aria-label="Close search">
              <IconX size={18} />
            </button>
          </div>
          <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-2">
            {error ? (
              <p className="px-3 py-6 text-center text-sm text-danger" role="alert">
                {error}
              </p>
            ) : noResults ? (
              <p className="px-3 py-8 text-center text-sm text-muted" role="status">
                Nothing in {ws?.name ?? "this workspace"} matches “{q}”.
              </p>
            ) : null}
            <ul ref={listRef} id={listId} role="listbox" aria-label="Results">
              {groups.map(({ g, list }) => (
                <li key={g} role="presentation">
                  <div className="px-3 pb-1 pt-2 text-xs font-semibold text-subtle" role="presentation">
                    {g}
                  </div>
                  <ul role="group" aria-label={g}>
                    {list.map((it) => {
                      const idx = ordered.indexOf(it);
                      return (
                        <li
                          key={it.id}
                          id={optionId(idx)}
                          data-index={idx}
                          role="option"
                          aria-selected={idx === active}
                          className={`flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2 text-sm ${idx === active ? "bg-accent-soft text-accent-soft-fg" : "hover:bg-surface-2"}`}
                          onMouseMove={() => setActive(idx)}
                          onClick={() => it.run()}
                        >
                          <span className={`shrink-0 ${idx === active ? "" : "text-muted"}`}>{it.icon}</span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate font-medium">{it.title}</span>
                            {it.detail ? <span className={`block truncate text-xs ${idx === active ? "" : "text-muted"}`}>{it.detail}</span> : null}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                </li>
              ))}
            </ul>
          </div>
          <div className="hidden items-center gap-3 border-t border-border bg-surface-2 px-4 py-2 text-xs text-subtle sm:flex">
            <span>
              <span className="kbd">↑</span> <span className="kbd">↓</span> to move
            </span>
            <span>
              <span className="kbd">Enter</span> to open
            </span>
            <span>
              <span className="kbd">Esc</span> to close
            </span>
          </div>
        </div>
      ) : null}
    </dialog>
  );
}
