// SPDX-License-Identifier: AGPL-3.0-or-later
// Workspace experience: home dashboard, usage against local quotas, onboarding, search, invitations
// (backend/src/virelo/api/routers/workspaceui.py), plus helpers that turn tool results into citations.

import { useEffect, useState } from "react";
import type { Asset, Conversation, Job, Role, Workspace } from "./types";

/* ------------------------------------------------------------------ API shapes */

export type HomeData = {
  workspace: Workspace;
  conversations: Conversation[];
  files: Asset[];
  jobs: { active: Job[]; recent: Job[] };
  counts: { conversations: number; files: number; files_bytes: number; members: number; answers_running: number };
  knowledge: { collections: number; documents: number; ready: number; indexing: number; failed: number; chunks: number };
};

export type UsageItem = { key: string; used: number; limit: number | null; unit: string };
export type UsageData = { items: UsageItem[] };

export type Onboarding = { workspace: boolean; upload: boolean; ask: boolean; web_search: boolean };

export type SearchConversation = Conversation & { snippet: string | null };
export type SearchDocument = { id: string; collection_id: string; title: string; source_url: string; status: string };
export type SearchResults = {
  query: string;
  results: {
    conversations?: SearchConversation[];
    files?: Asset[];
    documents?: SearchDocument[];
    collections?: { id: string; name: string; description: string }[];
    agents?: { id: string; name: string; slug: string; enabled: boolean }[];
    automations?: { id: string; name: string; enabled: boolean }[];
    projects?: { id: string; name: string }[];
  };
};

export type InvitationStatus = "pending" | "accepted" | "declined" | "revoked" | "expired";
export type Invitation = {
  id: string;
  workspace_id: string;
  workspace_name: string;
  email: string;
  role: Role;
  status: InvitationStatus;
  invited_by: { id: string; name: string; email: string } | null;
  created_at: string | null;
  expires_at: string | null;
  responded_at: string | null;
};

export const QUOTA_LABELS: Record<string, string> = {
  max_concurrent_runs: "Answers at once",
  daily_tokens: "Model tokens (24 h)",
  max_concurrent_jobs: "Background jobs at once",
  max_storage_gb: "File storage",
  max_workspaces: "Workspaces you own",
  images_per_day: "Images (24 h)",
  documents_per_day: "Documents indexed (24 h)",
  speech_seconds_per_day: "Speech seconds (24 h)",
  video_seconds_per_day: "Video seconds (24 h)",
  renders_per_day: "Video renders (24 h)",
};

/* ------------------------------------------------------------------ keyboard */

/** True on Apple platforms, where shortcuts use ⌘ instead of Ctrl. */
export function isMac(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent);
}

export function modKey(): string {
  return isMac() ? "⌘" : "Ctrl";
}

/** The modifier key label, decided after hydration so server and client render the same first. */
export function useModKey(): string {
  const [key, setKey] = useState("Ctrl");
  useEffect(() => setKey(modKey()), []);
  return key;
}

/** True while focus is in a text field, where single-key shortcuts must not fire. */
export function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

export const OPEN_SEARCH_EVENT = "virelo:open-search";
export const OPEN_SHORTCUTS_EVENT = "virelo:open-shortcuts";

/* ------------------------------------------------------------------ citations from tool results */

export type Source =
  | { kind: "web"; url: string; title: string; via: "read" | "search" | "agent" }
  | { kind: "knowledge"; title: string; location: string; url: string | null; n: number | null }
  | { kind: "attachment"; title: string; id: string | null };

/** Only http(s) URLs become links; everything else is shown as text. */
export function safeHttpUrl(u: string): string | null {
  try {
    const url = new URL(u.trim());
    return url.protocol === "http:" || url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

export function hostOf(u: string): string {
  try {
    return new URL(u).hostname.replace(/^www\./, "");
  } catch {
    return u;
  }
}

function argString(args: unknown, key: string): string {
  if (!args || typeof args !== "object") return "";
  const v = (args as Record<string, unknown>)[key];
  return typeof v === "string" ? v : "";
}

/** Parse web_search output (routers: research/tools.py web_search) into results. */
export function parseWebSearch(result: string): { title: string; url: string }[] {
  const out: { title: string; url: string }[] = [];
  const re = /^\s*\d+\.\s+(.+?)\n\s+(https?:\/\/\S+)/gm;
  let m: RegExpExecArray | null;
  while ((m = re.exec(result)) && out.length < 20) {
    const url = safeHttpUrl(m[2]);
    if (url) out.push({ title: m[1].replace(/\s+\(\d{4}-\d{2}-\d{2}[^)]*\)$/, "").trim(), url });
  }
  return out;
}

/** Parse search_knowledge output (agents/knowledge_tools.py): "[n] Title (page 3) <url>" headers. */
export function parseKnowledge(result: string): { n: number; title: string; location: string; url: string | null }[] {
  const out: { n: number; title: string; location: string; url: string | null }[] = [];
  const re = /^\[(\d+)\]\s+(.+?)(?:\s+<(https?:\/\/[^>\s]+)>)?\s*$/gm;
  let m: RegExpExecArray | null;
  while ((m = re.exec(result)) && out.length < 20) {
    let title = m[2].trim();
    let location = "";
    const loc = /^(.*)\s+\(((?:page|slide|sheet|heading)\s[^)]*)\)$/.exec(title);
    if (loc) {
      title = loc[1].trim();
      location = loc[2];
    }
    out.push({ n: Number(m[1]), title, location, url: m[3] ? safeHttpUrl(m[3]) : null });
  }
  return out;
}

const URL_RE = /https?:\/\/[^\s<>"')\]]+/g;

/** Sources a tool call contributed, for citation chips. */
export function sourcesOfTool(name: string, args: unknown, result: string | null): Source[] {
  const res = result ?? "";
  if (name === "browse" || name === "fetch_url") {
    const final = /^URL:\s*(\S+)/m.exec(res)?.[1] ?? argString(args, "url");
    const url = safeHttpUrl(final);
    if (!url || /^(Could not|Only )/.test(res)) return [];
    const title = /^Title:\s*(.+)$/m.exec(res)?.[1]?.trim() || hostOf(url);
    return [{ kind: "web", url, title, via: "read" }];
  }
  if (name === "web_search") return parseWebSearch(res).map((r) => ({ kind: "web", url: r.url, title: r.title, via: "search" }));
  if (name === "search_knowledge")
    return parseKnowledge(res).map((k) => ({ kind: "knowledge", title: k.title, location: k.location, url: k.url, n: k.n }));
  if (name === "read_attachment") {
    const m = /^File:\s+(.+?)\s+\([^)]*\), part/m.exec(res);
    return m ? [{ kind: "attachment", title: m[1], id: argString(args, "attachment_id") || null }] : [];
  }
  if (name === "delegate" || name === "assign") {
    const urls = Array.from(new Set(res.match(URL_RE) ?? [])).slice(0, 8);
    return urls.flatMap((u) => {
      const url = safeHttpUrl(u.replace(/[.,;:]+$/, ""));
      return url ? [{ kind: "web" as const, url, title: hostOf(url), via: "agent" as const }] : [];
    });
  }
  return [];
}

/** All sources of an answer, de-duplicated: pages read first, then documents, then search results. */
export function collectSources(tools: { name: string; args: unknown; result: string | null }[]): Source[] {
  const all = tools.flatMap((t) => sourcesOfTool(t.name, t.args, t.result));
  const rank = (s: Source) => (s.kind === "web" ? (s.via === "read" ? 0 : s.via === "agent" ? 2 : 3) : s.kind === "knowledge" ? 1 : 1);
  const seen = new Set<string>();
  const out: Source[] = [];
  for (const s of [...all].sort((a, b) => rank(a) - rank(b))) {
    const key = s.kind === "web" ? `w:${s.url.replace(/\/$/, "")}` : s.kind === "knowledge" ? `k:${s.title}` : `a:${s.title}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(s);
  }
  return out;
}

/** A friendly label for a tool name. */
export const TOOL_LABELS: Record<string, string> = {
  current_datetime: "Date & time",
  calculate: "Calculator",
  fetch_url: "Read web page",
  browse: "Browse",
  web_search: "Web search",
  search_knowledge: "Knowledge search",
  read_attachment: "Read attachment",
  delegate: "Delegated",
  assign: "Assigned",
  http_request: "HTTP request",
  create_image: "Create image",
  create_speech: "Text to speech",
  create_video: "Create video",
};

/** One line describing what a tool call did, from its arguments. */
export function toolSummary(name: string, args: unknown): string {
  if (name === "web_search" || name === "search_knowledge") {
    const q = argString(args, "query");
    return q ? `“${q}”` : "";
  }
  if (name === "browse" || name === "fetch_url") {
    const u = safeHttpUrl(argString(args, "url"));
    if (!u) return argString(args, "url");
    const url = new URL(u);
    return url.hostname.replace(/^www\./, "") + (url.pathname === "/" ? "" : url.pathname);
  }
  if (name === "delegate" || name === "assign") {
    const who = argString(args, "specialist") || argString(args, "agent") || argString(args, "member") || argString(args, "to");
    return who ? `to ${who}` : "";
  }
  return "";
}
