// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, errorMessage, redirectToLogin } from "./api";
import type { Conversation, Me, Workspace } from "./types";

const WS_KEY = "virelo.workspace";

type AppState = {
  me: Me;
  workspaces: Workspace[];
  workspace: Workspace | null;
  setWorkspaceId: (id: string) => void;
  refreshMe: () => Promise<void>;
  refreshWorkspaces: () => Promise<Workspace[]>;
  conversations: Conversation[];
  conversationsLoading: boolean;
  conversationsError: string | null;
  refreshConversations: () => Promise<void>;
  upsertConversation: (c: Conversation) => void;
  removeConversation: (id: string) => void;
  sidebarOpen: boolean;
  setSidebarOpen: (open: boolean) => void;
};

const Ctx = createContext<AppState | null>(null);

export function useApp(): AppState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useApp must be used inside <AppProvider>");
  return v;
}

function readStoredWorkspace(): string | null {
  try {
    return window.localStorage.getItem(WS_KEY);
  } catch {
    return null;
  }
}

function storeWorkspace(id: string) {
  try {
    window.localStorage.setItem(WS_KEY, id);
  } catch {
    /* private mode: selection just won't persist */
  }
}

type Boot = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; me: Me; workspaces: Workspace[] };

export function AppProvider({ children, loading, error }: {
  children: ReactNode;
  loading: ReactNode;
  error: (message: string, retry: () => void) => ReactNode;
}) {
  const [boot, setBoot] = useState<Boot>({ status: "loading" });
  const [workspaceId, setWorkspaceIdState] = useState<string | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationsLoading, setConversationsLoading] = useState(false);
  const [conversationsError, setConversationsError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const convRequest = useRef(0);

  const load = useCallback(async () => {
    setBoot({ status: "loading" });
    try {
      const me = await api<Me>("/auth/me");
      if (!me.mfa_verified) {
        redirectToLogin(true);
        return;
      }
      const workspaces = await api<Workspace[]>("/workspaces");
      const stored = readStoredWorkspace();
      const pick = workspaces.find((w) => w.id === stored)?.id ?? workspaces[0]?.id ?? null;
      setWorkspaceIdState(pick);
      setBoot({ status: "ready", me, workspaces });
    } catch (e) {
      setBoot({ status: "error", message: errorMessage(e) });
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const refreshMe = useCallback(async () => {
    const me = await api<Me>("/auth/me");
    setBoot((b) => (b.status === "ready" ? { ...b, me } : b));
  }, []);

  const refreshWorkspaces = useCallback(async () => {
    const workspaces = await api<Workspace[]>("/workspaces");
    setBoot((b) => (b.status === "ready" ? { ...b, workspaces } : b));
    setWorkspaceIdState((cur) => (cur && workspaces.some((w) => w.id === cur) ? cur : (workspaces[0]?.id ?? null)));
    return workspaces;
  }, []);

  const setWorkspaceId = useCallback((id: string) => {
    storeWorkspace(id);
    setWorkspaceIdState(id);
  }, []);

  const refreshConversations = useCallback(async () => {
    if (!workspaceId) {
      setConversations([]);
      return;
    }
    const req = ++convRequest.current;
    setConversationsLoading(true);
    setConversationsError(null);
    try {
      const list = await api<Conversation[]>(`/workspaces/${workspaceId}/conversations`);
      if (req === convRequest.current) setConversations(list);
    } catch (e) {
      if (req === convRequest.current) setConversationsError(errorMessage(e));
    } finally {
      if (req === convRequest.current) setConversationsLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    if (boot.status !== "ready") return;
    setConversations([]);
    refreshConversations();
  }, [boot.status, refreshConversations]);

  const upsertConversation = useCallback(
    (c: Conversation) => {
      if (c.workspace_id !== workspaceId) return;
      setConversations((list) => {
        const rest = list.filter((x) => x.id !== c.id);
        return [c, ...rest].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      });
    },
    [workspaceId],
  );

  const removeConversation = useCallback((id: string) => {
    setConversations((list) => list.filter((x) => x.id !== id));
  }, []);

  const value = useMemo<AppState | null>(() => {
    if (boot.status !== "ready") return null;
    return {
      me: boot.me,
      workspaces: boot.workspaces,
      workspace: boot.workspaces.find((w) => w.id === workspaceId) ?? null,
      setWorkspaceId,
      refreshMe,
      refreshWorkspaces,
      conversations,
      conversationsLoading,
      conversationsError,
      refreshConversations,
      upsertConversation,
      removeConversation,
      sidebarOpen,
      setSidebarOpen,
    };
  }, [
    boot,
    workspaceId,
    setWorkspaceId,
    refreshMe,
    refreshWorkspaces,
    conversations,
    conversationsLoading,
    conversationsError,
    refreshConversations,
    upsertConversation,
    removeConversation,
    sidebarOpen,
  ]);

  if (boot.status === "loading") return <>{loading}</>;
  if (boot.status === "error") return <>{error(boot.message, load)}</>;
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/**
 * The workspace named by a `/w/{id}/...` route, from the signed-in user's memberships (null if they aren't a member).
 * Makes it the current workspace so the sidebar follows the page.
 */
export function useRouteWorkspace(id: string): Workspace | null {
  const { workspaces, workspace, setWorkspaceId } = useApp();
  const ws = workspaces.find((w) => w.id === id) ?? null;
  useEffect(() => {
    if (ws && workspace?.id !== ws.id) setWorkspaceId(ws.id);
  }, [ws, workspace?.id, setWorkspaceId]);
  return ws;
}
