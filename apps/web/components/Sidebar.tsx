// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { canManage, canWrite, ROLE_LABELS, type Conversation, type Workspace } from "@/lib/types";
import { OPEN_SEARCH_EVENT, OPEN_SHORTCUTS_EVENT, useModKey } from "@/lib/workspaceui";
import {
  IconBook,
  IconBrain,
  IconCode,
  IconCheck,
  IconChevronDown,
  IconDots,
  IconFlask,
  IconFolder,
  IconGauge,
  IconImage,
  IconLogout,
  IconPencil,
  IconPlus,
  IconSearch,
  IconSettings,
  IconShield,
  IconSparkle,
  IconTrash,
  IconUsers,
  IconVideo,
  IconX,
} from "./icons";
import { IconFlow } from "./automation/icons";
import { IconHome, IconKeyboard } from "./search/icons";
import { IconMegaphone } from "./social/icons";
import { IconPackage } from "./hub/icons";
import { Alert, Avatar, ConfirmDialog, Dialog, DropdownMenu, Field, Logo, SubmitButton } from "./ui";

/* ------------------------------------------------------------------ grouping */

function groupConversations(list: Conversation[]): { label: string; items: Conversation[] }[] {
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const t0 = startOfToday.getTime();
  const day = 86400000;
  const groups: { label: string; items: Conversation[] }[] = [
    { label: "Today", items: [] },
    { label: "Yesterday", items: [] },
    { label: "Previous 7 days", items: [] },
    { label: "Previous 30 days", items: [] },
    { label: "Older", items: [] },
  ];
  for (const c of list) {
    const t = new Date(c.updated_at).getTime();
    if (t >= t0) groups[0].items.push(c);
    else if (t >= t0 - day) groups[1].items.push(c);
    else if (t >= t0 - 7 * day) groups[2].items.push(c);
    else if (t >= t0 - 30 * day) groups[3].items.push(c);
    else groups[4].items.push(c);
  }
  return groups.filter((g) => g.items.length > 0);
}

/* ------------------------------------------------------------------ workspace switcher */

function CreateWorkspaceDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (w: Workspace) => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setName("");
      setError(null);
    }
  }, [open]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const w = await api<Workspace>("/workspaces", { body: { name: name.trim() } });
      onCreated(w);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={onClose} title="Create a workspace" description="Workspaces keep conversations and members separate, for example per team or project.">
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="ws-name">
          <input id="ws-name" className="input" maxLength={200} value={name} onChange={(e) => setName(e.target.value)} autoFocus required placeholder="e.g. Finance team" />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim()}>
            Create workspace
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function WorkspaceSwitcher() {
  const { workspaces, workspace, setWorkspaceId, refreshWorkspaces } = useApp();
  const router = useRouter();
  const [creating, setCreating] = useState(false);

  return (
    <>
      <DropdownMenu
        label="Switch workspace"
        triggerClassName="flex w-full items-center gap-2.5 rounded-lg border border-border bg-surface px-2.5 py-2 text-left hover:bg-surface-2"
        menuClassName="w-full min-w-[15rem]"
        trigger={
          <>
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-teal-soft text-xs font-bold text-teal-soft-fg" aria-hidden="true">
              {(workspace?.name ?? "?").trim().charAt(0).toUpperCase()}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-semibold">{workspace?.name ?? "No workspace"}</span>
              {workspace?.role ? <span className="block text-xs text-muted">{ROLE_LABELS[workspace.role]}</span> : null}
            </span>
            <IconChevronDown size={16} className="shrink-0 text-muted" />
          </>
        }
      >
        {(close) => (
          <>
            <div className="px-2 pb-1 pt-1.5 text-xs font-semibold uppercase tracking-wider text-subtle">Workspaces</div>
            <div className="max-h-64 overflow-y-auto scroll-thin">
              {workspaces.map((w) => (
                <button
                  key={w.id}
                  type="button"
                  role="menuitem"
                  className="menu-item"
                  onClick={() => {
                    close();
                    if (w.id !== workspace?.id) {
                      setWorkspaceId(w.id);
                      router.push("/");
                    }
                  }}
                >
                  <span className="min-w-0 flex-1 truncate">{w.name}</span>
                  {w.id === workspace?.id ? <IconCheck size={16} className="text-accent" /> : null}
                </button>
              ))}
            </div>
            <div className="menu-sep" />
            {workspace ? (
              <Link role="menuitem" className="menu-item" href={`/w/${workspace.id}/settings`} onClick={close}>
                <IconUsers size={16} />
                {canManage(workspace.role) ? "Workspace settings & members" : "Workspace members"}
              </Link>
            ) : null}
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              onClick={() => {
                close();
                setCreating(true);
              }}
            >
              <IconPlus size={16} />
              Create workspace
            </button>
          </>
        )}
      </DropdownMenu>
      <CreateWorkspaceDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={async (w) => {
          await refreshWorkspaces();
          setWorkspaceId(w.id);
          router.push("/");
        }}
      />
    </>
  );
}

/* ------------------------------------------------------------------ conversation item */

function ConversationItem({ c, active, writable, onDelete }: { c: Conversation; active: boolean; writable: boolean; onDelete: (c: Conversation) => void }) {
  const { upsertConversation, setSidebarOpen } = useApp();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(c.title);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (editing) {
      setTitle(c.title);
      setError(null);
      requestAnimationFrame(() => inputRef.current?.select());
    }
  }, [editing, c.title]);

  const save = async () => {
    const t = title.trim();
    if (!t || t === c.title) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      const updated = await api<Conversation>(`/conversations/${c.id}`, { method: "PATCH", body: { title: t } });
      upsertConversation({ ...c, ...updated });
      setEditing(false);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  };

  if (editing) {
    return (
      <li className="px-1 py-0.5">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
          className="flex items-center gap-1"
        >
          <input
            ref={inputRef}
            className="input min-h-8 flex-1 px-2 py-1 text-sm"
            value={title}
            maxLength={300}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setEditing(false);
            }}
            onBlur={() => {
              if (!saving) save();
            }}
            aria-label="Conversation title"
            disabled={saving}
          />
          {saving ? <span className="spinner text-muted" aria-hidden="true" /> : null}
        </form>
        {error ? <p className="px-1 pt-1 text-xs text-danger">{error}</p> : null}
      </li>
    );
  }

  return (
    <li className="group relative">
      <Link
        href={`/c/${c.id}`}
        onClick={() => setSidebarOpen(false)}
        aria-current={active ? "page" : undefined}
        className={`block truncate rounded-lg py-2 pl-3 pr-9 text-sm no-underline ${
          active ? "bg-accent-soft font-semibold text-accent-soft-fg" : "text-fg hover:bg-surface-3"
        }`}
        title={c.title}
        onDoubleClick={(e) => {
          if (!writable) return;
          e.preventDefault();
          setEditing(true);
        }}
      >
        {c.title || "New conversation"}
      </Link>
      {writable ? (
        <div className={`absolute right-1 top-1/2 -translate-y-1/2 ${active ? "" : "opacity-100 md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100"}`}>
          <DropdownMenu label={`Actions for ${c.title}`} align="right" triggerClassName="icon-btn h-7 w-7" trigger={<IconDots size={16} />}>
            {(close) => (
              <>
                <button
                  type="button"
                  role="menuitem"
                  className="menu-item"
                  onClick={() => {
                    close();
                    setEditing(true);
                  }}
                >
                  <IconPencil size={15} /> Rename
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="menu-item menu-item-danger"
                  onClick={() => {
                    close();
                    onDelete(c);
                  }}
                >
                  <IconTrash size={15} /> Delete
                </button>
              </>
            )}
          </DropdownMenu>
        </div>
      ) : null}
    </li>
  );
}

/* ------------------------------------------------------------------ user menu */

function UserMenu() {
  const { me } = useApp();
  const [signingOut, setSigningOut] = useState(false);
  const signOut = async () => {
    setSigningOut(true);
    try {
      await api("/auth/logout", { method: "POST", redirectOn401: false });
    } catch {
      /* the cookie is cleared server-side; go to sign-in regardless */
    }
    window.location.href = "/login";
  };
  return (
    <DropdownMenu
      label="Account menu"
      direction="up"
      triggerClassName="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left hover:bg-surface-3"
      menuClassName="w-full min-w-[15rem]"
      trigger={
        <>
          <Avatar name={me.user.name} email={me.user.email} />
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-semibold">{me.user.name || me.user.email.split("@")[0]}</span>
            <span className="block truncate text-xs text-muted">{me.user.email}</span>
          </span>
          <IconChevronDown size={16} className="shrink-0 rotate-180 text-muted" />
        </>
      }
    >
      {(close) => (
        <>
          <Link role="menuitem" className="menu-item" href="/settings" onClick={close}>
            <IconSettings size={16} /> Settings
          </Link>
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              close();
              window.dispatchEvent(new Event(OPEN_SHORTCUTS_EVENT));
            }}
          >
            <IconKeyboard size={16} /> Keyboard shortcuts
          </button>
          {me.user.is_superadmin ? (
            <a role="menuitem" className="menu-item" href="/admin">
              <IconShield size={16} /> Admin console
            </a>
          ) : null}
          <div className="menu-sep" />
          <button type="button" role="menuitem" className="menu-item" onClick={signOut} disabled={signingOut}>
            {signingOut ? <span className="spinner" aria-hidden="true" /> : <IconLogout size={16} />} Sign out
          </button>
        </>
      )}
    </DropdownMenu>
  );
}

/* ------------------------------------------------------------------ workspace pages */

function WorkspaceNav({ workspaceId, pathname, onNavigate }: { workspaceId: string; pathname: string; onNavigate: () => void }) {
  const links = [
    { href: `/w/${workspaceId}`, label: "Home", Icon: IconHome, exact: true },
    { href: `/w/${workspaceId}/studio`, label: "Studio", Icon: IconImage },
    { href: `/w/${workspaceId}/studio/video`, label: "Video editor", Icon: IconVideo },
    { href: `/w/${workspaceId}/files`, label: "Files", Icon: IconFolder },
    { href: `/w/${workspaceId}/knowledge`, label: "Knowledge", Icon: IconBook },
    { href: `/w/${workspaceId}/agents`, label: "Agents", Icon: IconSparkle },
    { href: `/w/${workspaceId}/departments`, label: "Departments", Icon: IconUsers },
    { href: `/w/${workspaceId}/workforce`, label: "Workforce", Icon: IconGauge },
    { href: `/w/${workspaceId}/automations`, label: "Automations", Icon: IconFlow },
    { href: `/w/${workspaceId}/social`, label: "Social", Icon: IconMegaphone },
    { href: `/w/${workspaceId}/evals`, label: "Evaluations", Icon: IconFlask },
    { href: `/w/${workspaceId}/code`, label: "Code", Icon: IconCode },
    { href: `/w/${workspaceId}/hub`, label: "Hub", Icon: IconPackage },
    { href: `/w/${workspaceId}/ai-providers`, label: "AI providers", Icon: IconBrain },
  ];
  return (
    <nav className="mt-3" aria-label="Workspace">
      <ul className="space-y-0.5">
        {links.map(({ href, label, Icon, exact }) => {
          const within = (h: string) => pathname === h || pathname.startsWith(`${h}/`);
          // the most specific link only; Home only on the home page itself
          const active = exact ? pathname === href : within(href) && !links.some((l) => l.href.length > href.length && within(l.href));
          return (
            <li key={href}>
              <Link
                href={href}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm no-underline ${
                  active ? "bg-accent-soft font-semibold text-accent-soft-fg" : "text-fg hover:bg-surface-3"
                }`}
              >
                <Icon size={16} className={active ? "" : "text-muted"} />
                {label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/* ------------------------------------------------------------------ sidebar */

export function Sidebar() {
  const { workspace, conversations, conversationsLoading, conversationsError, refreshConversations, removeConversation, setSidebarOpen } = useApp();
  const pathname = usePathname();
  const router = useRouter();
  const [deleting, setDeleting] = useState<Conversation | null>(null);
  const activeId = pathname.startsWith("/c/") ? pathname.slice(3).split("/")[0] : null;
  const writable = canWrite(workspace?.role);
  const [filter, setFilter] = useState("");
  const mod = useModKey();
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return f ? conversations.filter((c) => (c.title || "New conversation").toLowerCase().includes(f)) : conversations;
  }, [conversations, filter]);
  const groups = useMemo(() => groupConversations(shown), [shown]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-4 pb-3 pt-4">
        <Link href="/" className="rounded-md no-underline" onClick={() => setSidebarOpen(false)} aria-label="Virelo home">
          <Logo size={28} />
        </Link>
        <button type="button" className="icon-btn md:hidden" onClick={() => setSidebarOpen(false)} aria-label="Close sidebar">
          <IconX size={18} />
        </button>
      </div>

      <div className="px-3">
        <WorkspaceSwitcher />
        <div className="mt-3 flex gap-2">
          <Link
            href="/"
            onClick={() => setSidebarOpen(false)}
            className={`btn btn-primary min-w-0 flex-1 ${writable ? "" : "pointer-events-none opacity-55"}`}
            aria-disabled={!writable}
            tabIndex={writable ? undefined : -1}
            title={writable ? `New chat (${mod}+Shift+O)` : "Viewers can't start conversations"}
          >
            <IconPlus size={16} /> New chat
          </Link>
          <button
            type="button"
            className="btn btn-secondary shrink-0 px-3"
            onClick={() => {
              setSidebarOpen(false);
              window.dispatchEvent(new Event(OPEN_SEARCH_EVENT));
            }}
            aria-label={`Search (${mod}+K)`}
            title={`Search (${mod}+K)`}
            aria-keyshortcuts={mod === "⌘" ? "Meta+K" : "Control+K"}
          >
            <IconSearch size={16} />
            <span className="kbd hidden text-[0.7rem] lg:inline">{mod}K</span>
          </button>
        </div>
        {workspace ? <WorkspaceNav workspaceId={workspace.id} pathname={pathname} onNavigate={() => setSidebarOpen(false)} /> : null}
      </div>

      {workspace && conversations.length > 8 ? (
        <div className="mt-4 px-3">
          <label htmlFor="conv-filter" className="sr-only">
            Filter conversations by title
          </label>
          <div className="relative">
            <IconSearch size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-subtle" />
            <input
              id="conv-filter"
              type="search"
              className="input min-h-8 py-1 pl-8 text-sm"
              placeholder="Filter conversations"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setFilter("");
              }}
              autoComplete="off"
            />
          </div>
        </div>
      ) : null}
      <nav className="scroll-thin mt-4 min-h-0 flex-1 overflow-y-auto px-2 pb-3" aria-label="Conversations">
        {conversationsLoading && conversations.length === 0 ? (
          <div className="space-y-2 px-2 pt-1" role="status" aria-label="Loading conversations">
            {[70, 55, 80, 45, 65].map((w, i) => (
              <div key={i} className="skeleton h-7" style={{ width: `${w}%` }} />
            ))}
          </div>
        ) : conversationsError ? (
          <div className="px-2">
            <Alert kind="danger" action={<button type="button" className="btn btn-ghost btn-sm" onClick={refreshConversations}>Retry</button>}>
              Couldn&apos;t load conversations.
            </Alert>
          </div>
        ) : !workspace ? (
          <p className="px-3 py-6 text-center text-sm text-muted">Create a workspace to start chatting.</p>
        ) : groups.length === 0 && filter.trim() ? (
          <div className="px-3 py-6 text-center">
            <p className="text-sm font-medium">No titles match “{filter.trim()}”</p>
            <button
              type="button"
              className="btn btn-ghost btn-sm mt-2"
              onClick={() => window.dispatchEvent(new Event(OPEN_SEARCH_EVENT))}
            >
              Search messages too ({mod}+K)
            </button>
          </div>
        ) : groups.length === 0 ? (
          <div className="px-3 py-8 text-center">
            <p className="text-sm font-medium">No conversations yet</p>
            <p className="mt-1 text-xs text-muted">{writable ? "Start one with “New chat”." : "Nothing has been discussed in this workspace yet."}</p>
          </div>
        ) : (
          groups.map((g) => (
            <div key={g.label} className="mb-3">
              <h3 className="px-3 pb-1 pt-2 text-xs font-semibold text-subtle">{g.label}</h3>
              <ul className="space-y-0.5">
                {g.items.map((c) => (
                  <ConversationItem key={c.id} c={c} active={c.id === activeId} writable={writable} onDelete={setDeleting} />
                ))}
              </ul>
            </div>
          ))
        )}
      </nav>

      <div className="border-t border-border p-2">
        <UserMenu />
      </div>

      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete conversation?"
        confirmLabel="Delete"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/conversations/${deleting.id}`, { method: "DELETE" });
          removeConversation(deleting.id);
          if (deleting.id === activeId) router.push("/");
        }}
      >
        <span className="font-semibold text-fg">{deleting?.title}</span> and all of its messages will be permanently deleted for
        everyone in this workspace.
      </ConfirmDialog>
    </div>
  );
}
