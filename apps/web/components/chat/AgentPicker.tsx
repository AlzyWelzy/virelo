// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Agent } from "@/lib/types";
import { AgentAvatar } from "../agents/shared";
import { IconCheck, IconChevronDown, IconSettings } from "../icons";
import { DropdownMenu, LogoMark } from "../ui";

/** Choose who answers in this conversation: the Virelo supervisor (default) or one of the workspace's agents. */
export function AgentPicker({ workspaceId, value, onChange, disabled, busy }: {
  workspaceId: string;
  value: Agent | null;
  onChange: (a: Agent | null) => void;
  disabled?: boolean;
  busy?: boolean;
}) {
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let off = false;
    setAgents(null);
    setFailed(false);
    api<Agent[]>(`/workspaces/${workspaceId}/agents`)
      .then((l) => !off && setAgents(l))
      .catch(() => !off && setFailed(true));
    return () => {
      off = true;
    };
  }, [workspaceId]);

  const label = value ? value.name : "Virelo";
  if (disabled) {
    return (
      <span className="inline-flex max-w-48 items-center gap-1.5 rounded-lg px-2 py-1 text-sm" title={value ? `This conversation uses ${value.name}` : undefined}>
        {value ? <AgentAvatar agent={value} size={20} /> : <LogoMark size={20} />}
        <span className="truncate">{label}</span>
      </span>
    );
  }
  return (
    <DropdownMenu
      align="right"
      label={`Answering agent: ${label}. Change agent`}
      triggerClassName="btn btn-ghost btn-sm max-w-56"
      trigger={
        <>
          {busy ? <span className="spinner" aria-hidden="true" /> : value ? <AgentAvatar agent={value} size={20} /> : <LogoMark size={20} />}
          <span className="truncate">{label}</span>
          <IconChevronDown size={14} className="shrink-0 text-muted" />
        </>
      }
      menuClassName="w-72"
    >
      {(close) => (
        <>
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              close();
              if (value) onChange(null);
            }}
          >
            <LogoMark size={20} />
            <span className="min-w-0 flex-1 text-left">
              <span className="block">Virelo</span>
              <span className="block text-xs text-muted">Supervisor: delegates to specialists and agents</span>
            </span>
            {!value ? <IconCheck size={16} /> : null}
          </button>
          <div className="menu-sep" />
          {agents === null && !failed ? (
            <div className="px-3 py-2 text-xs text-muted" role="status">
              Loading agents…
            </div>
          ) : failed ? (
            <div className="px-3 py-2 text-xs text-muted">Couldn&apos;t load agents.</div>
          ) : agents && agents.length === 0 ? (
            <div className="px-3 py-2 text-xs text-muted">No custom agents in this workspace yet.</div>
          ) : (
            <div className="scroll-thin max-h-72 overflow-y-auto">
              {agents?.map((a) => (
                <button
                  key={a.id}
                  type="button"
                  role="menuitem"
                  className="menu-item"
                  disabled={!a.enabled}
                  title={a.enabled ? undefined : "This agent is disabled"}
                  onClick={() => {
                    close();
                    if (a.id !== value?.id) onChange(a);
                  }}
                >
                  <AgentAvatar agent={a} size={20} />
                  <span className="min-w-0 flex-1 text-left">
                    <span className="block truncate">
                      {a.name}
                      {a.enabled ? "" : " (disabled)"}
                    </span>
                    {a.config.description ? <span className="block truncate text-xs text-muted">{a.config.description}</span> : null}
                  </span>
                  {value?.id === a.id ? <IconCheck size={16} /> : null}
                </button>
              ))}
            </div>
          )}
          <div className="menu-sep" />
          <Link role="menuitem" className="menu-item" href={`/w/${workspaceId}/agents`} onClick={close}>
            <IconSettings size={16} /> Manage agents
          </Link>
        </>
      )}
    </DropdownMenu>
  );
}
