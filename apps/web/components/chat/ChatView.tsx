// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { isAbort, uploadFile } from "@/lib/uploads";
import { isTyping } from "@/lib/workspaceui";
import { useApp } from "@/lib/app-context";
import type { CommentCounts } from "@/lib/collab";
import {
  canManage,
  canWrite,
  isActiveRun,
  type Agent,
  type Conversation,
  type ConversationDetail,
  type Message,
  type Run,
  type RunEvent,
} from "@/lib/types";
import { TopBar } from "../AppShell";
import { CommentsPanel } from "../collab/Comments";
import { CommentsDrawer } from "../collab/CommentsDrawer";
import { IconComment } from "../collab/icons";
import { ProjectAttach } from "../code/ProjectAttach";
import { IconCalculator, IconChat, IconChevronDown, IconClock, IconGlobe, IconLock, IconPencil, IconRefresh, IconSparkle } from "../icons";
import { AgentAvatar } from "../agents/shared";
import { Invitations } from "../home/Invitations";
import { Alert, EmptyState, ErrorState, LogoMark } from "../ui";
import type { ModelSelection } from "@/lib/byok";
import { useExternalAck } from "../byok/shared";
import { AgentPicker } from "./AgentPicker";
import { ModelPicker } from "./ModelPicker";
import { RunApprovals } from "./Approvals";
import { Composer, type ComposerHandle, type PendingAttachment } from "./Composer";
import { AssistantMessage, attachmentsOf, RunNotice, segmentsFromMessage, UserMessage, type Segment } from "./Messages";

/* ------------------------------------------------------------------ state */

type Draft = {
  segments: Segment[];
  phase: "waiting" | "streaming" | "saving";
  reconnecting: boolean;
  polling: boolean;
};

const emptyDraft = (): Draft => ({ segments: [], phase: "waiting", reconnecting: false, polling: false });

// Hand-off from the empty "new chat" view to /c/<id>, so the first message shows instantly.
const seedCache = new Map<string, ConversationDetail>();

function summary(c: ConversationDetail): Conversation {
  return { id: c.id, workspace_id: c.workspace_id, title: c.title, created_at: c.created_at, updated_at: c.updated_at };
}

function applyEvent(d: Draft, ev: Exclude<RunEvent, { type: "done" | "approval_required" }>): Draft {
  const segs = d.segments.slice();
  const last = segs[segs.length - 1];
  let phase: Draft["phase"] = d.phase === "waiting" ? "streaming" : d.phase;
  switch (ev.type) {
    case "text":
      if (last?.kind === "text") segs[segs.length - 1] = { ...last, text: last.text + ev.delta };
      else segs.push({ kind: "text", text: ev.delta });
      break;
    case "thinking":
      if (last?.kind === "thinking") segs[segs.length - 1] = { ...last, text: last.text + ev.delta };
      else segs.push({ kind: "thinking", text: ev.delta });
      break;
    case "tool_call":
      if (!segs.some((s) => s.kind === "tool" && s.id === ev.id && ev.id))
        segs.push({ kind: "tool", id: ev.id, name: ev.name, args: ev.args, result: null });
      break;
    case "tool_result": {
      const i = segs.findIndex((s) => s.kind === "tool" && s.id === ev.id && s.result === null);
      if (i >= 0) segs[i] = { ...(segs[i] as Extract<Segment, { kind: "tool" }>), result: ev.content ?? "" };
      else segs.push({ kind: "tool", id: ev.id, name: ev.name, args: null, result: ev.content ?? "" });
      break;
    }
    case "notice":
      segs.push({ kind: "notice", text: ev.message });
      break;
    case "model_done":
      phase = "saving";
      break;
  }
  return { ...d, segments: segs, phase, reconnecting: false };
}

/* ------------------------------------------------------------------ examples */

const EXAMPLES: { icon: ReactNode; title: string; prompt: string }[] = [
  { icon: <IconClock size={18} />, title: "Time zones", prompt: "What's the date in Tokyo right now?" },
  { icon: <IconCalculator size={18} />, title: "Exact maths", prompt: "Calculate the compound interest on 2,50,000 at 7.5% for 6 years" },
  { icon: <IconGlobe size={18} />, title: "Read a web page", prompt: "Summarise https://www.gnu.org/licenses/agpl-3.0.html" },
  { icon: <IconSparkle size={18} />, title: "Explain & compare", prompt: "Compare TCP and UDP in a short table, then give one real-world use for each." },
];

function Welcome({ onPick, disabled, viewer, agent }: { onPick: (p: string) => void; disabled: boolean; viewer: boolean; agent: Agent | null }) {
  if (agent && !viewer)
    return (
      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-center justify-center px-4 py-10">
        <AgentAvatar agent={agent} size={52} />
        <h1 className="mt-5 text-center text-2xl font-bold tracking-tight sm:text-3xl">Chat with {agent.name}</h1>
        <p className="mt-2 max-w-lg text-center text-sm text-muted">{agent.config.description || "A custom agent in this workspace."}</p>
        {agent.config.approval_tools?.length ? (
          <p className="mt-3 max-w-lg text-center text-xs text-muted">
            It asks for your approval before using {agent.config.approval_tools.join(", ")}.
          </p>
        ) : null}
      </div>
    );
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-center justify-center px-4 py-10">
      <LogoMark size={52} />
      <h1 className="mt-5 text-center text-2xl font-bold tracking-tight sm:text-3xl">How can Virelo help today?</h1>
      <p className="mt-2 max-w-lg text-center text-sm text-muted">
        One intelligence. An entire digital workforce. Ask a question, or try one of these. Virelo can use tools to check the
        time, do exact calculations and read web pages.
      </p>
      {viewer ? (
        <Alert kind="info" className="mt-6 w-full max-w-lg" title="View-only access">
          You&apos;re a viewer in this workspace. You can read conversations but not start new ones.
        </Alert>
      ) : (
        <div className="mt-8 grid w-full gap-3 sm:grid-cols-2">
          {EXAMPLES.map((ex) => (
            <button
              key={ex.prompt}
              type="button"
              disabled={disabled}
              onClick={() => onPick(ex.prompt)}
              className="card group flex items-start gap-3 p-4 text-left transition-colors hover:border-accent hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent-soft-fg">{ex.icon}</span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold">{ex.title}</span>
                <span className="mt-0.5 block text-sm text-muted">{ex.prompt}</span>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ThreadSkeleton() {
  return (
    <div className="mx-auto w-full max-w-3xl space-y-8 px-4 py-8" role="status" aria-label="Loading conversation">
      <div className="flex justify-end">
        <div className="skeleton h-10 w-2/5 rounded-2xl" />
      </div>
      <div className="flex gap-3">
        <div className="skeleton h-7 w-7 rounded-lg" />
        <div className="flex-1 space-y-2.5">
          <div className="skeleton h-4 w-11/12" />
          <div className="skeleton h-4 w-4/5" />
          <div className="skeleton h-4 w-3/5" />
        </div>
      </div>
      <div className="flex justify-end">
        <div className="skeleton h-10 w-1/3 rounded-2xl" />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ view */

export function ChatView({ conversationId }: { conversationId: string | null }) {
  const app = useApp();
  const router = useRouter();
  const appRef = useRef(app);
  appRef.current = app;

  const [conv, setConv] = useState<ConversationDetail | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error" | "notfound">(conversationId ? "loading" : "ready");
  const [loadError, setLoadError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [activeRun, setActiveRun] = useState<Run | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [atBottom, setAtBottom] = useState(true);
  const [agent, setAgent] = useState<Agent | null>(null);
  const [agentBusy, setAgentBusy] = useState(false);
  // The model of a new chat (applied when it is created) and a nudge for the model picker to reload.
  const [modelSel, setModelSel] = useState<ModelSelection>("default");
  const [modelRefresh, setModelRefresh] = useState(0);
  const ack = useExternalAck();
  const [approvalNudge, setApprovalNudge] = useState(0);
  const [pendingApprovals, setPendingApprovals] = useState(0);
  // Comments: null = drawer closed; "" = whole conversation; otherwise one message.
  const [commentsOn, setCommentsOn] = useState<string | null>(null);
  const [highlightComment, setHighlightComment] = useState<string | null>(null);
  const [counts, setCounts] = useState<CommentCounts | null>(null);
  const [attachments, setAttachments] = useState<PendingAttachment[]>([]);
  // Editing the last user message: its id while the composer holds its text.
  const [editingId, setEditingId] = useState<string | null>(null);
  const uploadAborts = useRef(new Map<string, AbortController>());
  const composerRef = useRef<ComposerHandle>(null);

  const convIdRef = useRef<string | null>(conversationId);
  const esRef = useRef<EventSource | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const finalizedRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  /* ---------------------------------------------------------------- streaming */

  const stopStreams = () => {
    esRef.current?.close();
    esRef.current = null;
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = null;
  };

  const finalize = async (runId: string) => {
    if (finalizedRef.current === runId) return;
    finalizedRef.current = runId;
    stopStreams();
    const id = convIdRef.current;
    if (!id) return;
    try {
      const fresh = await api<ConversationDetail>(`/conversations/${id}`);
      if (convIdRef.current !== id) return;
      setConv(fresh);
      setDraft(null);
      setActiveRun(null);
      setStopping(false);
      appRef.current.upsertConversation(summary(fresh));
      const again = fresh.active_runs.find((r) => r.id !== runId);
      if (again) attach(again);
    } catch (e) {
      if (convIdRef.current !== id) return;
      setDraft(null);
      setActiveRun(null);
      setStopping(false);
      setSendError(`The answer finished, but it couldn't be loaded: ${errorMessage(e)}`);
    }
  };

  const startPolling = (runId: string, every = 2000, quiet = false) => {
    if (pollRef.current) return;
    if (!quiet) setDraft((d) => (d ? { ...d, polling: true, reconnecting: false } : d));
    const tick = async () => {
      try {
        const r = await api<Run>(`/runs/${runId}`);
        if (finalizedRef.current === runId) return;
        setActiveRun(r);
        if (!isActiveRun(r.status)) finalize(runId);
      } catch {
        /* transient: keep polling */
      }
    };
    pollRef.current = setInterval(tick, every);
    tick();
  };

  const attach = (run: Run) => {
    stopStreams();
    finalizedRef.current = null;
    setActiveRun(run);
    setDraft(emptyDraft());
    setStopping(false);
    if (typeof EventSource === "undefined") {
      startPolling(run.id);
      return;
    }
    let errors = 0;
    let sawId = false;
    let hadError = false;
    const es = new EventSource(`/api/runs/${run.id}/events`);
    esRef.current = es;
    es.onopen = () => {
      // A reconnect without a resume position replays from the start: drop what we showed.
      if (hadError && !sawId) setDraft(emptyDraft());
      hadError = false;
      setDraft((d) => (d ? { ...d, reconnecting: false } : d));
    };
    es.onmessage = (e: MessageEvent<string>) => {
      errors = 0;
      if (e.lastEventId) sawId = true;
      let ev: RunEvent;
      try {
        ev = JSON.parse(e.data) as RunEvent;
      } catch {
        return;
      }
      if (ev.type === "done") {
        es.close();
        finalize(run.id);
        return;
      }
      if (ev.type === "approval_required") {
        setApprovalNudge((n) => n + 1);
        return;
      }
      setActiveRun((r) => (r && r.status === "queued" ? { ...r, status: "running" } : r));
      setDraft((d) => applyEvent(d ?? emptyDraft(), ev));
    };
    es.onerror = () => {
      hadError = true;
      errors += 1;
      if (es.readyState === EventSource.CLOSED || errors >= 5) {
        es.close();
        if (esRef.current === es) esRef.current = null;
        startPolling(run.id);
      } else {
        setDraft((d) => (d ? { ...d, reconnecting: true } : d));
      }
    };
  };

  /* ---------------------------------------------------------------- load */

  useEffect(() => {
    convIdRef.current = conversationId;
    stopStreams();
    setDraft(null);
    setActiveRun(null);
    setSendError(null);
    setStopping(false);
    stickRef.current = true;
    setAgent(null);
    setEditingId(null);
    if (!conversationId) {
      setConv(null);
      setLoadState("ready");
      return;
    }
    api<{ agent: Agent | null }>(`/conversations/${conversationId}/agent`)
      .then((b) => {
        if (convIdRef.current === conversationId) setAgent(b.agent);
      })
      .catch(() => {
        /* the conversation load reports errors */
      });
    const seeded = seedCache.get(conversationId);
    if (seeded) {
      seedCache.delete(conversationId);
      setConv(seeded);
      setLoadState("ready");
      if (seeded.active_runs[0]) {
        setActiveRun(seeded.active_runs[0]);
        setDraft(emptyDraft());
      }
    } else {
      setConv(null);
      setLoadState("loading");
    }
    let cancelled = false;
    api<ConversationDetail>(`/conversations/${conversationId}`)
      .then((c) => {
        if (cancelled) return;
        setConv(c);
        setLoadState("ready");
        const a = appRef.current;
        if (c.workspace_id !== a.workspace?.id && a.workspaces.some((w) => w.id === c.workspace_id)) a.setWorkspaceId(c.workspace_id);
        if (c.active_runs[0]) attach(c.active_runs[0]);
        else {
          setDraft(null);
          setActiveRun(null);
        }
      })
      .catch((e) => {
        if (cancelled) return;
        if (e instanceof ApiError && (e.status === 404 || e.status === 422)) setLoadState("notfound");
        else {
          setLoadError(errorMessage(e));
          setLoadState("error");
        }
      });
    return () => {
      cancelled = true;
      stopStreams();
    };
  }, [conversationId, reloadKey]);

  const convReady = conv?.id === conversationId && conversationId !== null;
  const loadCounts = useCallback(async () => {
    if (!conversationId) return;
    try {
      setCounts(await api<CommentCounts>(`/comments/counts?target_type=conversation&target_id=${conversationId}`));
    } catch {
      setCounts(null);
    }
  }, [conversationId]);

  useEffect(() => {
    setCounts(null);
    setCommentsOn(null);
    if (!convReady) return;
    loadCounts();
    const c = new URLSearchParams(window.location.search).get("comment");
    if (c) {
      setHighlightComment(c);
      setCommentsOn("");
    }
  }, [convReady, loadCounts]);

  const closeComments = useCallback(() => {
    setCommentsOn(null);
    setHighlightComment(null);
  }, []);

  const showMessage = (id: string) => {
    setCommentsOn(null);
    const el = document.getElementById(`msg-${id}`);
    if (el) {
      stickRef.current = false;
      el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  };

  useEffect(() => {
    const t = conv?.title;
    document.title = conversationId && t ? `${t} · Virelo` : "Virelo";
  }, [conv?.title, conversationId]);

  /* ---------------------------------------------------------------- scrolling */

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
    stickRef.current = near;
    setAtBottom(near);
  };

  const scrollToBottom = (smooth = false) => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  };

  useLayoutEffect(() => {
    if (stickRef.current) scrollToBottom();
  }, [conv, draft]);

  /* ---------------------------------------------------------------- actions */

  const workspaceId = conv?.workspace_id ?? app.workspace?.id ?? null;
  const role = app.workspaces.find((w) => w.id === workspaceId)?.role ?? null;
  const writable = canWrite(role);
  const running = activeRun !== null;

  const readyAttachments = () => attachments.filter((a) => a.assetId).map((a) => a.assetId as string);
  const attachmentParts = (): Message["parts"] =>
    attachments
      .filter((a) => a.assetId)
      .map((a) => ({ type: "attachment" as const, id: a.assetId as string, name: a.name, mime: a.mime, kind: a.kind as "file", size_bytes: a.size }));

  const send = async (text: string) => {
    const content = text.trim();
    if (!content || sending || running || !writable) return;
    if (attachments.some((a) => !a.assetId)) return;
    if (editingId) {
      await resend(content);
      return;
    }
    const files = readyAttachments();
    setSending(true);
    setSendError(null);
    stickRef.current = true;

    if (!conversationId) {
      const ws = app.workspace;
      if (!ws) {
        setSending(false);
        return;
      }
      let created: Conversation | null = null;
      try {
        created = await api<Conversation>(`/workspaces/${ws.id}/conversations`, { body: {} });
        if (agent && agent.workspace_id === ws.id) await api(`/conversations/${created.id}/agent`, { method: "PUT", body: { agent_id: agent.id } });
        if (modelSel !== "default") await api(`/conversations/${created.id}/model`, { method: "PUT", body: { model: modelSel } });
        const res = await api<{ message: Message; run: Run }>(`/conversations/${created.id}/messages`, { body: { content, attachments: files } });
        seedCache.set(created.id, { ...created, messages: [res.message], active_runs: [res.run], failed_runs: [] });
        app.upsertConversation(created);
        setInput("");
        setAttachments([]);
        router.push(`/c/${created.id}`);
      } catch (e) {
        if (created) api(`/conversations/${created.id}`, { method: "DELETE" }).catch(() => {});
        setSending(false);
        if (await ackAndRetry(e, content)) return;
        setSendError(errorMessage(e));
        if (e instanceof ApiError && e.status === 409) setModelRefresh((k) => k + 1);
      }
      return;
    }

    const temp: Message = {
      id: `pending-${Date.now()}`,
      role: "user",
      content,
      parts: attachmentParts(),
      run_id: null,
      created_at: new Date().toISOString(),
    };
    const keptAttachments = attachments;
    setConv((c) => (c ? { ...c, messages: [...c.messages, temp] } : c));
    setInput("");
    setAttachments([]);
    try {
      const res = await api<{ message: Message; run: Run }>(`/conversations/${conversationId}/messages`, { body: { content, attachments: files } });
      setConv((c) => (c ? { ...c, messages: c.messages.map((m) => (m.id === temp.id ? res.message : m)) } : c));
      attach(res.run);
      if (conv) app.upsertConversation({ ...summary(conv), updated_at: new Date().toISOString() });
    } catch (e) {
      setConv((c) => (c ? { ...c, messages: c.messages.filter((m) => m.id !== temp.id) } : c));
      setInput(content);
      setAttachments(keptAttachments);
      setSending(false);
      if (await ackAndRetry(e, content)) return;
      setSendError(errorMessage(e));
      if (e instanceof ApiError && e.status === 409) {
        // The conversation's model cannot be used: keep the message on screen and refresh the model menu.
        // Any other conflict (an answer already running) reloads the conversation, which shows the run.
        if (e.code === "external_model_unavailable") setModelRefresh((k) => k + 1);
        else setReloadKey((k) => k + 1);
      }
    } finally {
      setSending(false);
    }
  };

  /** Answer the last message again; with `content`, replace its text (and attachments) first. */
  const retry = async (content?: string) => {
    if (!conversationId || !conv || sending || running || !writable) return;
    setSending(true);
    setSendError(null);
    stickRef.current = true;
    try {
      const body: { content?: string; attachments?: string[] } = {};
      if (content !== undefined) {
        body.content = content;
        body.attachments = readyAttachments();
      }
      const res = await api<{ message: Message; run: Run }>(`/conversations/${conversationId}/retry`, { body });
      setConv((c) => {
        if (!c) return c;
        const i = c.messages.findIndex((m) => m.id === res.message.id);
        const kept = i >= 0 ? c.messages.slice(0, i) : c.messages;
        return { ...c, messages: [...kept, res.message], failed_runs: c.failed_runs.filter((r) => r.id !== c.messages[i]?.run_id) };
      });
      if (content !== undefined) {
        setInput("");
        setAttachments([]);
        setEditingId(null);
      }
      attach(res.run);
      app.upsertConversation({ ...summary(conv), updated_at: new Date().toISOString() });
    } catch (e) {
      setSendError(errorMessage(e));
      if (e instanceof ApiError && e.status === 409) setReloadKey((k) => k + 1);
    } finally {
      setSending(false);
    }
  };

  const resend = (content: string) => retry(content);

  const lastUser = [...(conv?.messages ?? [])].reverse().find((m) => m.role === "user" && !m.id.startsWith("pending-")) ?? null;
  const canEditLast = Boolean(lastUser && writable && !running && !sending && (!lastUser.created_by || lastUser.created_by === app.me.user.id));

  const startEdit = () => {
    if (!lastUser || !canEditLast) return;
    for (const c of uploadAborts.current.values()) c.abort();
    uploadAborts.current.clear();
    setEditingId(lastUser.id);
    setInput(lastUser.content);
    setAttachments(
      attachmentsOf(lastUser.parts).map((a) => ({
        key: a.id,
        name: a.name,
        size: a.size_bytes,
        progress: 1,
        assetId: a.id,
        mime: a.mime,
        kind: a.kind,
        error: null,
      })),
    );
    requestAnimationFrame(() => composerRef.current?.focus());
  };

  const cancelEdit = () => {
    setEditingId(null);
    setInput("");
    setAttachments([]);
  };

  const addAttachments = (files: File[]) => {
    const ws = workspaceId;
    if (!ws) return;
    for (const file of files) {
      const key = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const ctl = new AbortController();
      uploadAborts.current.set(key, ctl);
      setAttachments((list) => [
        ...list,
        { key, name: file.name, size: file.size, progress: 0, assetId: null, mime: file.type || "application/octet-stream", kind: "file", error: null },
      ]);
      uploadFile(ws, file, {
        signal: ctl.signal,
        onProgress: (loaded) =>
          setAttachments((list) => list.map((a) => (a.key === key ? { ...a, progress: file.size ? loaded / file.size : 1 } : a))),
      })
        .then((asset) =>
          setAttachments((list) =>
            list.map((a) => (a.key === key ? { ...a, progress: 1, assetId: asset.id, mime: asset.mime, kind: asset.kind, size: asset.size_bytes } : a)),
          ),
        )
        .catch((e) => {
          if (isAbort(e)) return;
          setAttachments((list) => list.map((a) => (a.key === key ? { ...a, error: errorMessage(e) } : a)));
        })
        .finally(() => uploadAborts.current.delete(key));
    }
  };

  const removeAttachment = (key: string) => {
    uploadAborts.current.get(key)?.abort();
    uploadAborts.current.delete(key);
    setAttachments((list) => list.filter((a) => a.key !== key));
  };

  // Uploads in flight are cancelled when the view goes away (the asset may still be created; it stays in Files).
  useEffect(() => {
    const aborts = uploadAborts.current;
    return () => {
      for (const c of aborts.values()) c.abort();
      aborts.clear();
    };
  }, []);

  // "/" focuses the message box from anywhere on the page (not while typing elsewhere).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey && !isTyping(e.target) && !document.querySelector("dialog[open]")) {
        e.preventDefault();
        composerRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  /** A first message to an external model waits for the user's one-time acknowledgement, then goes out. */
  const ackAndRetry = async (e: unknown, content: string): Promise<boolean> => {
    if (!(e instanceof ApiError && e.code === "external_ai_ack_required")) return false;
    const ok = await ack.request();
    if (!ok) {
      setSendError("Not sent. Choose the local model for this conversation, or confirm to use the external model.");
      return true;
    }
    setModelRefresh((k) => k + 1);
    await send(content);
    return true;
  };

  const stop = async () => {
    if (!activeRun || stopping) return;
    setStopping(true);
    try {
      await api(`/runs/${activeRun.id}/cancel`, { method: "POST" });
      // The stream will report the end; poll as well so the UI settles promptly.
      startPolling(activeRun.id, 1500, true);
    } catch (e) {
      setStopping(false);
      setSendError(errorMessage(e));
    }
  };

  // "/?prompt=..." (onboarding) pre-fills the message box of a new chat; nothing is sent until the user does.
  useEffect(() => {
    if (conversationId) return;
    const prompt = new URLSearchParams(window.location.search).get("prompt");
    if (!prompt) return;
    setInput(prompt.slice(0, 2000));
    router.replace("/");
    requestAnimationFrame(() => composerRef.current?.focus());
  }, [conversationId, router]);

  // A new chat's chosen agent belongs to the workspace it was chosen in.
  useEffect(() => {
    if (!conversationId && agent && agent.workspace_id !== workspaceId) setAgent(null);
  }, [conversationId, agent, workspaceId]);

  // A new chat's model choice starts at the workspace default in every workspace.
  useEffect(() => {
    if (!conversationId) setModelSel("default");
  }, [conversationId, workspaceId]);

  const chooseAgent = async (a: Agent | null) => {
    if (!conversationId) {
      setAgent(a); // bound when the first message creates the conversation
      return;
    }
    setAgentBusy(true);
    setSendError(null);
    try {
      const b = await api<{ agent: Agent | null }>(`/conversations/${conversationId}/agent`, { method: "PUT", body: { agent_id: a?.id ?? null } });
      setAgent(b.agent);
      setModelRefresh((k) => k + 1); // the agent may bring its own model
    } catch (e) {
      setSendError(errorMessage(e));
    } finally {
      setAgentBusy(false);
    }
  };

  /* ---------------------------------------------------------------- render */

  if (!app.workspace && !conversationId) {
    return (
      <>
        <TopBar title="Virelo" border={false} />
        <div className="flex flex-1 flex-col items-center justify-center gap-5 px-4">
          <div className="w-full max-w-2xl">
            <Invitations />
          </div>
          <EmptyState icon={<IconChat size={22} />} title="No workspace yet">
            Use the workspace menu in the sidebar to create one, or accept an invitation. Conversations and members live inside a
            workspace.
          </EmptyState>
        </div>
      </>
    );
  }

  if (loadState === "notfound") {
    return (
      <>
        <TopBar title="Conversation not found" />
        <div className="flex flex-1 items-center justify-center">
          <EmptyState
            icon={<IconChat size={22} />}
            title="This conversation doesn't exist"
            action={
              <Link href="/" className="btn btn-primary">
                Start a new chat
              </Link>
            }
          >
            It may have been deleted, or it belongs to a workspace you&apos;re not a member of.
          </EmptyState>
        </div>
      </>
    );
  }

  if (loadState === "error") {
    return (
      <>
        <TopBar title="Conversation" />
        <div className="flex flex-1 items-center justify-center">
          <ErrorState title="Couldn't load this conversation" message={loadError} onRetry={() => setReloadKey((k) => k + 1)} />
        </div>
      </>
    );
  }

  const messages = conv?.messages ?? [];
  const showWelcome = loadState === "ready" && messages.length === 0 && !draft;

  const unplaced = new Map((conv?.failed_runs ?? []).map((r) => [r.id, r]));
  const items: ReactNode[] = messages.map((m, i) => {
    const next = messages[i + 1];
    const notice =
      m.run_id && unplaced.has(m.run_id) && next?.run_id !== m.run_id && !(activeRun && activeRun.id === m.run_id)
        ? unplaced.get(m.run_id)
        : undefined;
    if (notice) unplaced.delete(notice.id);
    const pending = m.id.startsWith("pending-");
    const n = counts?.messages[m.id] ?? 0;
    const isLast = i === messages.length - 1;
    const editable = m.id === lastUser?.id && canEditLast && editingId === null;
    return (
      <div key={m.id} id={`msg-${m.id}`} className="group/msg space-y-6 scroll-mt-4">
        {m.role === "user" ? (
          <UserMessage
            content={m.content}
            pending={pending}
            attachments={attachmentsOf(m.parts)}
            workspaceId={workspaceId}
            actions={
              editable ? (
                <button type="button" className="btn btn-ghost btn-sm h-7 px-2 text-xs text-muted" onClick={startEdit} title="Edit and resend (↑ in an empty message box)">
                  <IconPencil size={13} /> Edit
                </button>
              ) : null
            }
          />
        ) : (
          <AssistantMessage
            segments={segmentsFromMessage(m.parts, m.content)}
            workspaceId={workspaceId}
            actions={
              isLast && writable && !running && !sending && editingId === null ? (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => retry()} title="Answer the last message again">
                  <IconRefresh size={14} /> Regenerate
                </button>
              ) : null
            }
          />
        )}
        {!pending && conversationId ? (
          <div className={`-mt-5 flex ${m.role === "user" ? "justify-end" : "pl-10"}`}>
            <button
              type="button"
              className={`btn btn-ghost btn-sm h-7 px-2 text-xs text-muted ${n ? "" : "opacity-0 focus-visible:opacity-100 group-hover/msg:opacity-100 max-md:opacity-100"}`}
              onClick={() => setCommentsOn(m.id)}
              aria-label={n ? `${n} comment${n === 1 ? "" : "s"} on this message` : "Comment on this message"}
            >
              <IconComment size={13} /> {n ? n : "Comment"}
            </button>
          </div>
        ) : null}
        {notice ? <RunNotice run={notice} /> : null}
        {notice && isLast && m.role === "user" && writable && !running && !sending && editingId === null ? (
          <div className="-mt-3 flex pl-10">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => retry()}>
              <IconRefresh size={14} /> Try again
            </button>
          </div>
        ) : null}
      </div>
    );
  });
  for (const r of unplaced.values()) items.push(<RunNotice key={`run-${r.id}`} run={r} />);

  let status: string | null = null;
  if (draft) {
    const last = draft.segments[draft.segments.length - 1];
    if (stopping) status = "Stopping…";
    else if (pendingApprovals > 0) status = "Waiting for your approval…";
    else if (draft.polling) status = "Live updates unavailable. Checking progress…";
    else if (draft.reconnecting) status = "Connection lost. Reconnecting…";
    else if (draft.phase === "saving") status = "Finishing up…";
    else if (activeRun?.status === "queued" && draft.phase === "waiting") status = "Waiting for a free worker…";
    else if (last?.kind === "tool" && last.result === null) status = "Using a tool…";
    else status = "Thinking…";
  }

  const disabledReason = !writable ? "You have view-only access to this workspace." : null;

  return (
    <>
      <TopBar title={conversationId ? (conv?.title ?? "") : "New chat"} border={!showWelcome}>
        {workspaceId && loadState === "ready" ? (
          <AgentPicker workspaceId={workspaceId} value={agent} onChange={chooseAgent} disabled={!writable || running || sending} busy={agentBusy} />
        ) : null}
        {workspaceId && loadState === "ready" ? (
          <ModelPicker
            workspaceId={workspaceId}
            conversationId={convReady ? conversationId : null}
            pending={modelSel}
            onPending={setModelSel}
            disabled={!writable || running || sending}
            requestAck={ack.request}
            onError={setSendError}
            refreshKey={modelRefresh}
          />
        ) : null}
        {conv ? <ProjectAttach conversationId={conv.id} workspaceId={conv.workspace_id} writable={writable} /> : null}
        {!writable ? (
          <span className="badge">
            <IconLock size={12} /> View only
          </span>
        ) : null}
        {convReady ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setCommentsOn((c) => (c === "" ? null : ""))}
            aria-expanded={commentsOn !== null}
            aria-label={counts?.total ? `Comments, ${counts.total}` : "Comments"}
            title="Comments"
          >
            <IconComment size={16} />
            <span className="max-sm:sr-only">{counts?.total ? counts.total : "Comments"}</span>
          </button>
        ) : null}
      </TopBar>
      {convReady && conv && commentsOn !== null ? (
        <CommentsDrawer
          open
          onClose={closeComments}
          title={commentsOn ? "Comments on message" : "Comments"}
          subtitle={
            commentsOn ? (
              <button type="button" className="text-xs text-accent hover:underline" onClick={() => setCommentsOn("")}>
                Show all comments in this conversation
              </button>
            ) : (
              conv.title
            )
          }
        >
          <CommentsPanel
            workspaceId={conv.workspace_id}
            targetType="conversation"
            targetId={conv.id}
            messageId={commentsOn || null}
            highlightId={highlightComment}
            onCount={loadCounts}
            onOpenMessage={showMessage}
          />
        </CommentsDrawer>
      ) : null}

      <div className="relative flex min-h-0 flex-1 flex-col">
        <div ref={scrollRef} onScroll={onScroll} className="scroll-thin flex min-h-0 flex-1 flex-col overflow-y-auto" aria-live="polite" aria-busy={running}>
          {loadState === "loading" ? (
            <ThreadSkeleton />
          ) : showWelcome ? (
            <Welcome onPick={(p) => send(p)} disabled={sending || !writable} viewer={!writable} agent={agent} />
          ) : (
            <div className="mx-auto w-full max-w-3xl space-y-6 px-4 pb-6 pt-6 sm:px-6">
              {items}
              {draft ? <AssistantMessage segments={draft.segments} streaming status={status} workspaceId={workspaceId} /> : null}
              {activeRun ? <RunApprovals key={activeRun.id} runId={activeRun.id} nudge={approvalNudge} manage={canManage(role) || app.me.user.is_superadmin} onPendingChange={setPendingApprovals} /> : null}
            </div>
          )}
        </div>

        {!atBottom && !showWelcome ? (
          <button
            type="button"
            className="btn btn-secondary btn-sm absolute bottom-3 left-1/2 -translate-x-1/2 rounded-full"
            onClick={() => {
              stickRef.current = true;
              scrollToBottom(true);
            }}
          >
            <IconChevronDown size={14} /> Latest
          </button>
        ) : null}
      </div>

      {ack.dialog}
      <div className="shrink-0 px-3 pb-3 sm:px-6 sm:pb-5">
        <div className="mx-auto w-full max-w-3xl">
          {sendError ? (
            <Alert
              kind="danger"
              className="mb-2.5"
              action={
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSendError(null)}>
                  Dismiss
                </button>
              }
            >
              {sendError}
            </Alert>
          ) : null}
          <Composer
            ref={composerRef}
            value={input}
            onChange={setInput}
            onSend={() => send(input)}
            onStop={stop}
            running={running}
            sending={sending}
            stopping={stopping}
            disabledReason={disabledReason}
            autoFocus={writable}
            attachments={attachments}
            onAttach={workspaceId ? addAttachments : undefined}
            onRemoveAttachment={removeAttachment}
            editing={editingId !== null}
            onCancelEdit={cancelEdit}
            onEditLast={canEditLast ? startEdit : undefined}
          />
        </div>
      </div>
    </>
  );
}
