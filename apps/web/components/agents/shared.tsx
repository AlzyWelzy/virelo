// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import type { Agent, AgentTool, ToolRisk, Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { EmptyState } from "../ui";

export const RISK: Record<ToolRisk, { label: string; badge: string; hint: string }> = {
  low: { label: "Low risk", badge: "badge badge-success", hint: "Reads your own data or computes something. No network, no side effects." },
  medium: { label: "Medium risk", badge: "badge badge-warning", hint: "Reads from the open internet. Results are untrusted text." },
  high: { label: "High risk", badge: "badge badge-danger", hint: "Can change something outside Virelo. Approval in the chat is on by default." },
};

export function RiskBadge({ risk }: { risk: ToolRisk | null | undefined }) {
  if (!risk) return <span className="badge">Unknown tool</span>;
  const r = RISK[risk];
  return (
    <span className={r.badge} title={r.hint}>
      {r.label}
    </span>
  );
}

export const AGENT_COLORS = ["#5b3fe0", "#4a5fd6", "#14a89a", "#12704a", "#8f5200", "#bb2536", "#b0368f", "#4b5563"];

/** The agent's emoji (or initials) on its colour. Decorative: the name is always shown next to it. */
export function AgentAvatar({ agent, size = 32 }: { agent: Pick<Agent, "name" | "avatar" | "color">; size?: number }) {
  const initials = agent.name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0])
    .join("")
    .toUpperCase();
  return (
    <span
      aria-hidden="true"
      className="inline-flex shrink-0 items-center justify-center rounded-lg font-semibold text-white"
      style={{ width: size, height: size, fontSize: agent.avatar ? size * 0.5 : size * 0.38, background: agent.color || "#5b3fe0" }}
    >
      {agent.avatar || initials || "?"}
    </span>
  );
}

/** The tool registry is the same for every workspace; load it once per page. */
export function useAgentTools() {
  const [tools, setTools] = useState<AgentTool[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      setTools(await api<AgentTool[]>("/agent-tools"));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  return { tools, error, reload: load };
}

export function useAgents(workspaceId: string) {
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      setAgents(await api<Agent[]>(`/workspaces/${workspaceId}/agents`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [workspaceId]);
  useEffect(() => {
    load();
  }, [load]);
  return { agents, setAgents, error, reload: load };
}

/** Top bar plus a "workspace not found" state, shared by the agents, departments and workforce pages. */
export function WorkspacePage({ workspaceId, title, icon, children }: {
  workspaceId: string;
  title: string;
  icon: ReactNode;
  children: (ws: Workspace) => ReactNode;
}) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · ${title}` : title} />
      {ws ? (
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">{children(ws)}</div>
        </div>
      ) : (
        <EmptyState
          className="flex-1"
          icon={icon}
          title="Workspace not found"
          action={
            <Link href="/" className="btn btn-primary">
              Back to chat
            </Link>
          }
        >
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      )}
    </>
  );
}

/** Small on/off switch with a visible label. */
export function Toggle({ id, checked, onChange, label, hint, disabled }: {
  id: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  label: ReactNode;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label htmlFor={id} className={`flex items-start gap-3 ${disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer"}`}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="min-w-0">
        <span className="block text-sm font-medium">{label}</span>
        {hint ? <span className="block text-xs text-muted">{hint}</span> : null}
      </span>
    </label>
  );
}

export function percent(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${Math.round(v * 1000) / 10}%`;
}

export function ms(v: number | null | undefined): string {
  if (!v) return "—";
  return v < 1000 ? `${v} ms` : `${(v / 1000).toFixed(v < 10000 ? 1 : 0)} s`;
}
