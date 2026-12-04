// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { memo, type ReactNode } from "react";
import type { AttachmentPart, MessagePart, Run } from "@/lib/types";
import { collectSources, sourcesOfTool, TOOL_LABELS, toolSummary } from "@/lib/workspaceui";
import { IconAlert, IconBook, IconBrain, IconCheck, IconChevronRight, IconFile, IconGlobe, IconInfo, IconSearch, IconTool, IconUsers } from "../icons";
import { Markdown } from "../Markdown";
import { CopyButton, LogoMark } from "../ui";
import { AttachmentChips, SourceChip, Sources } from "./Sources";

/* ------------------------------------------------------------------ segments */

export type Segment =
  | { kind: "thinking"; text: string }
  | { kind: "tool"; id: string; name: string; args: unknown; result: string | null }
  | { kind: "text"; text: string }
  | { kind: "notice"; text: string };

/** Turn a saved assistant message (parts + final content) into display segments. */
export function segmentsFromMessage(parts: MessagePart[] | null, content: string): Segment[] {
  const out: Segment[] = [];
  const tools = new Map<string, Extract<Segment, { kind: "tool" }>>();
  for (const p of parts ?? []) {
    if (p.type === "thinking" && p.content) out.push({ kind: "thinking", text: p.content });
    else if (p.type === "tool_call") {
      const seg = { kind: "tool" as const, id: p.id, name: p.name, args: p.args, result: null as string | null };
      tools.set(p.id, seg);
      out.push(seg);
    } else if (p.type === "tool_result") {
      const seg = tools.get(p.id);
      if (seg) seg.result = p.content ?? "";
      else out.push({ kind: "tool", id: p.id, name: p.name, args: null, result: p.content ?? "" });
    }
  }
  if (content) out.push({ kind: "text", text: content });
  return out;
}

/* ------------------------------------------------------------------ tool card */

function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? name.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function ToolIcon({ name }: { name: string }) {
  if (name === "web_search") return <IconSearch size={13} />;
  if (name === "browse" || name === "fetch_url" || name === "http_request") return <IconGlobe size={13} />;
  if (name === "search_knowledge") return <IconBook size={13} />;
  if (name === "read_attachment") return <IconFile size={13} />;
  if (name === "delegate" || name === "assign") return <IconUsers size={13} />;
  return <IconTool size={13} />;
}

function argsSummary(name: string, args: unknown): string {
  const known = toolSummary(name, args);
  if (known) return known;
  if (args === null || args === undefined) return "";
  if (typeof args !== "object") return String(args);
  const vals = Object.values(args as Record<string, unknown>)
    .map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
    .filter(Boolean);
  const s = vals.join(", ");
  return s.length > 80 ? `${s.slice(0, 79)}…` : s;
}

function pretty(v: unknown): string {
  if (typeof v === "string") {
    try {
      return JSON.stringify(JSON.parse(v), null, 2);
    } catch {
      return v;
    }
  }
  try {
    return JSON.stringify(v, null, 2);
  } catch {
    return String(v);
  }
}

function ToolCard({ seg, running, workspaceId }: { seg: Extract<Segment, { kind: "tool" }>; running: boolean; workspaceId: string | null }) {
  const summary = argsSummary(seg.name, seg.args);
  const pending = seg.result === null;
  const sources = pending ? [] : sourcesOfTool(seg.name, seg.args, seg.result);
  const task =
    (seg.name === "delegate" || seg.name === "assign") && seg.args && typeof seg.args === "object"
      ? String((seg.args as Record<string, unknown>).task ?? "")
      : "";
  return (
    <details className="group/tool my-2 overflow-hidden rounded-xl border border-border bg-surface">
      <summary className="flex cursor-pointer list-none items-center gap-2.5 px-3 py-2 text-sm hover:bg-surface-2 [&::-webkit-details-marker]:hidden">
        <IconChevronRight size={14} className="shrink-0 text-muted transition-transform group-open/tool:rotate-90" />
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-teal-soft text-teal-soft-fg">
          <ToolIcon name={seg.name} />
        </span>
        <span className="shrink-0 font-semibold">{toolLabel(seg.name)}</span>
        {summary ? <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted">{summary}</span> : <span className="flex-1" />}
        {pending ? (
          running ? (
            <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted">
              <span className="spinner" aria-hidden="true" style={{ width: 12, height: 12 }} /> Running
            </span>
          ) : (
            <span className="shrink-0 text-xs text-muted">No result</span>
          )
        ) : (
          <span className="inline-flex shrink-0 items-center gap-1 text-xs text-success">
            <IconCheck size={13} /> Done
          </span>
        )}
      </summary>
      <div className="space-y-3 border-t border-border bg-surface-2 px-3 py-3">
        {task ? (
          <div>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-subtle">Task</div>
            <p className="text-sm whitespace-pre-wrap break-words">{task}</p>
          </div>
        ) : null}
        {sources.length ? (
          <div>
            <div className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-subtle">{seg.name === "web_search" ? "Results" : "Sources"}</div>
            <ul className="flex flex-wrap gap-1.5">
              {sources.map((src, i) => (
                <li key={i} className="max-w-full sm:max-w-[20rem]">
                  <SourceChip source={src} workspaceId={workspaceId} />
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-subtle">Tool</div>
          <code className="font-mono text-xs">{seg.name}</code>
        </div>
        {seg.args !== null && seg.args !== undefined ? (
          <div>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-subtle">Input</div>
            <pre className="scroll-thin max-h-48 overflow-auto rounded-lg border border-border bg-surface p-2.5 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">
              {pretty(seg.args)}
            </pre>
          </div>
        ) : null}
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-subtle">Result</div>
          {pending ? (
            <p className="text-xs text-muted">{running ? "Waiting for the tool to finish…" : "The tool returned no result."}</p>
          ) : (
            <pre className="scroll-thin max-h-72 overflow-auto rounded-lg border border-border bg-surface p-2.5 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">
              {seg.result || "(empty)"}
            </pre>
          )}
        </div>
      </div>
    </details>
  );
}

/* ------------------------------------------------------------------ reasoning */

function Reasoning({ text, live }: { text: string; live: boolean }) {
  return (
    <details className="group/reason my-2">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1.5 rounded-md px-1.5 py-1 text-sm text-muted hover:bg-surface-2 hover:text-fg [&::-webkit-details-marker]:hidden">
        <IconChevronRight size={14} className="transition-transform group-open/reason:rotate-90" />
        <IconBrain size={15} />
        <span className="font-medium">{live ? "Reasoning…" : "Reasoning"}</span>
        {live ? <span className="pulse-dot ml-1" aria-hidden="true" /> : null}
      </summary>
      <div className="mt-1.5 ml-2 border-l-2 border-border pl-3.5 text-sm leading-relaxed whitespace-pre-wrap text-muted">{text}</div>
    </details>
  );
}

/* ------------------------------------------------------------------ messages */

export const UserMessage = memo(function UserMessage({ content, pending, attachments, workspaceId, actions }: {
  content: string;
  pending?: boolean;
  attachments?: AttachmentPart[];
  workspaceId?: string | null;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-end gap-2">
      <span className="sr-only">You said:</span>
      {attachments?.length ? <AttachmentChips files={attachments} workspaceId={workspaceId ?? null} /> : null}
      <div
        className={`max-w-[85%] rounded-2xl rounded-br-md bg-accent-soft px-4 py-2.5 text-[0.9375rem] leading-relaxed whitespace-pre-wrap break-words text-fg sm:max-w-[75%] ${pending ? "opacity-70" : ""}`}
      >
        {content}
      </div>
      {actions ? <div className="-mt-1 flex items-center gap-1">{actions}</div> : null}
    </div>
  );
});

/** Attachment parts of a saved user message. */
export function attachmentsOf(parts: MessagePart[] | null): AttachmentPart[] {
  return (parts ?? []).filter((p): p is AttachmentPart => p.type === "attachment");
}

export function AssistantAvatar() {
  return (
    <div className="mt-0.5 shrink-0" aria-hidden="true">
      <LogoMark size={28} />
    </div>
  );
}

export const AssistantMessage = memo(function AssistantMessage({ segments, streaming = false, status, workspaceId = null, actions }: {
  segments: Segment[];
  streaming?: boolean;
  status?: string | null;
  workspaceId?: string | null;
  actions?: ReactNode;
}) {
  const finalText = segments.filter((s): s is Extract<Segment, { kind: "text" }> => s.kind === "text").map((s) => s.text).join("\n\n");
  const last = segments[segments.length - 1];
  const sources = streaming
    ? []
    : collectSources(segments.filter((s): s is Extract<Segment, { kind: "tool" }> => s.kind === "tool").map((t) => ({ name: t.name, args: t.args, result: t.result })));
  return (
    <div className="flex gap-3">
      <AssistantAvatar />
      <div className="min-w-0 flex-1">
        <span className="sr-only">Virelo said:</span>
        {segments.map((s, i) => {
          const isLast = i === segments.length - 1;
          if (s.kind === "thinking") return <Reasoning key={i} text={s.text} live={streaming && isLast} />;
          if (s.kind === "tool") return <ToolCard key={`${s.id}-${i}`} seg={s} running={streaming} workspaceId={workspaceId} />;
          if (s.kind === "notice")
            return (
              <p key={i} className="my-2 flex items-center gap-1.5 text-xs text-muted">
                <IconInfo size={13} /> {s.text}
              </p>
            );
          return (
            <div key={i} className={`my-1 ${streaming && isLast ? "streaming-text" : ""}`}>
              <Markdown text={s.text} />
            </div>
          );
        })}
        {streaming && (!last || last.kind !== "text") ? (
          <div className="my-2 flex items-center gap-2 text-sm text-muted" role="status">
            <span className="pulse-dot" aria-hidden="true" />
            {status ?? "Working…"}
          </div>
        ) : null}
        {!streaming ? <Sources sources={sources} workspaceId={workspaceId} /> : null}
        {!streaming && (finalText || actions) ? (
          <div className="mt-1.5 flex flex-wrap items-center gap-1 text-muted">
            {finalText ? <CopyButton text={finalText} label="Copy" className="btn btn-ghost btn-sm" /> : null}
            {actions}
          </div>
        ) : null}
      </div>
    </div>
  );
});

export function RunNotice({ run }: { run: Run }) {
  const cancelled = run.status === "cancelled";
  const detail = run.error && !/^cancell?ed\.?$/i.test(run.error.trim()) ? run.error : null;
  return (
    <div className="flex gap-3">
      <div className="w-7 shrink-0" />
      <div
        className={`alert min-w-0 flex-1 ${cancelled ? "alert-warning" : "alert-danger"}`}
        role={cancelled ? "status" : "alert"}
      >
        <IconAlert className="alert-icon" size={18} />
        <div className="min-w-0">
          <div className="font-semibold">{cancelled ? "Answer stopped" : "This answer failed"}</div>
          {detail ? <div className="mt-0.5 break-words text-muted">{detail}</div> : null}
          {!cancelled && !detail ? <div className="mt-0.5 text-muted">The run ended without an error message.</div> : null}
          {cancelled && !detail ? <div className="mt-0.5 text-muted">The answer was stopped before it finished.</div> : null}
        </div>
      </div>
    </div>
  );
}
