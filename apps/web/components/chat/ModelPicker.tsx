// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { modelOptionLabel, useWorkspaceModels, type ConversationModel, type ExternalModel, type ModelSelection, type WorkspaceModels } from "@/lib/byok";
import { ExternalBadge } from "../byok/shared";
import { IconAlert, IconBrain, IconCheck, IconChevronDown, IconSettings } from "../icons";
import { DropdownMenu } from "../ui";

type Effective = { external: boolean; label: string; note: string | null; error: string | null };

/** What a new chat would use for a selection, from the workspace's model list. */
function preview(sel: ModelSelection, d: WorkspaceModels): Effective {
  const local = { external: false, label: d.local.label, note: null, error: null };
  if (sel === "local") return local;
  const id = sel === "default" ? d.default_model_id : sel;
  if (!id) return local;
  const m = d.models.find((x) => x.id === id);
  if (!m) return sel === "default" ? local : { ...local, error: "The chosen model no longer exists." };
  if (!m.available) {
    return sel === "default"
      ? { ...local, note: `The workspace default is not available: ${m.unavailable_reason}` }
      : { external: true, label: modelOptionLabel(m), note: null, error: m.unavailable_reason };
  }
  return { external: true, label: modelOptionLabel(m), note: null, error: null };
}

/**
 * Choose the model of a conversation: the workspace default, the local model, or one of the workspace's external
 * models (marked "External"). Hidden while the workspace has no external models and the conversation uses none.
 * For a new chat (`conversationId` null) the choice is kept by the caller and applied when the chat is created.
 */
export function ModelPicker({ workspaceId, conversationId, pending, onPending, disabled, requestAck, onError, refreshKey }: {
  workspaceId: string;
  conversationId: string | null;
  pending: ModelSelection;
  onPending: (s: ModelSelection) => void;
  disabled?: boolean;
  requestAck: (label?: string) => Promise<boolean>;
  onError: (message: string) => void;
  refreshKey: number;
}) {
  const { data, reload } = useWorkspaceModels(workspaceId);
  const [conv, setConv] = useState<ConversationModel | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    reload();
  }, [refreshKey, reload]);

  useEffect(() => {
    setConv(null);
    if (!conversationId) return;
    let off = false;
    api<ConversationModel>(`/conversations/${conversationId}/model`)
      .then((c) => !off && setConv(c))
      .catch(() => !off && setConv(null));
    return () => {
      off = true;
    };
  }, [conversationId, refreshKey]);

  if (!data) return null;
  const selection: ModelSelection = conversationId ? (conv?.selection ?? "default") : pending;
  const eff: Effective | null = conversationId
    ? conv
      ? conv.effective
        ? {
            external: conv.effective.external,
            label: conv.effective.label,
            note: conv.effective.fallback_reason,
            error: null,
          }
        : { external: true, label: "Unavailable model", note: null, error: conv.error }
      : null
    : preview(pending, data);
  const usesExternal = (eff?.external ?? false) || selection !== "default";
  if (data.models.length === 0 && !usesExternal) return null;
  if (!eff) return null;

  const choose = async (sel: ModelSelection, m?: ExternalModel) => {
    if (sel === selection) return;
    if (m && !data.acknowledged) {
      const ok = await requestAck(modelOptionLabel(m));
      if (!ok) return;
      reload();
    }
    if (!conversationId) {
      onPending(sel);
      return;
    }
    setBusy(true);
    try {
      setConv(await api<ConversationModel>(`/conversations/${conversationId}/model`, { method: "PUT", body: { model: sel } }));
    } catch (e) {
      onError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const defaultModel = data.models.find((m) => m.id === data.default_model_id);
  const ro = disabled || busy;
  const title = eff.error ?? eff.note ?? undefined;
  if (ro) {
    return (
      <span className="inline-flex max-w-64 items-center gap-1.5 rounded-lg px-2 py-1 text-sm" title={title}>
        {busy ? <span className="spinner" aria-hidden="true" /> : <IconBrain size={16} className="text-muted" />}
        <span className="truncate">{eff.label}</span>
        {eff.external ? <ExternalBadge className="shrink-0" /> : null}
      </span>
    );
  }
  return (
    <DropdownMenu
      align="right"
      label={`Model: ${eff.label}${eff.external ? " (external)" : ""}. Change model`}
      triggerClassName="btn btn-ghost btn-sm max-w-64"
      trigger={
        <>
          {busy ? <span className="spinner" aria-hidden="true" /> : eff.error ? <IconAlert size={16} className="text-danger" /> : <IconBrain size={16} className="text-muted" />}
          <span className="truncate" title={title}>
            {eff.label}
          </span>
          {eff.external ? <ExternalBadge className="shrink-0" /> : null}
          <IconChevronDown size={14} className="shrink-0 text-muted" />
        </>
      }
      menuClassName="w-80"
    >
      {(close) => (
        <>
          {eff.error || eff.note ? (
            <div className={`px-3 py-2 text-xs ${eff.error ? "text-danger" : "text-muted"}`} role="note">
              {eff.error ?? eff.note}
            </div>
          ) : null}
          <button type="button" role="menuitem" className="menu-item" onClick={() => {
              close();
              void choose("default");
            }}>
            <span className="min-w-0 flex-1 text-left">
              <span className="block">Workspace default</span>
              <span className="block truncate text-xs text-muted">{defaultModel ? modelOptionLabel(defaultModel) : data.local.label}</span>
            </span>
            {selection === "default" ? <IconCheck size={16} /> : null}
          </button>
          <button type="button" role="menuitem" className="menu-item" onClick={() => {
              close();
              void choose("local");
            }}>
            <span className="min-w-0 flex-1 text-left">
              <span className="block">{data.local.label}</span>
              <span className="block text-xs text-muted">Runs on this server; nothing leaves it</span>
            </span>
            {selection === "local" ? <IconCheck size={16} /> : null}
          </button>
          {data.models.length ? <div className="menu-sep" /> : null}
          <div className="scroll-thin max-h-72 overflow-y-auto">
            {data.models.map((m) => (
              <button
                key={m.id}
                type="button"
                role="menuitem"
                className="menu-item"
                disabled={!m.available}
                title={m.available ? undefined : (m.unavailable_reason ?? undefined)}
                onClick={() => {
              close();
              void choose(m.id, m);
            }}
              >
                <span className="min-w-0 flex-1 text-left">
                  <span className="block truncate">{m.label}</span>
                  <span className="block truncate text-xs text-muted">{m.available ? m.provider : m.unavailable_reason}</span>
                </span>
                <ExternalBadge className="shrink-0" />
                {selection === m.id ? <IconCheck size={16} /> : null}
              </button>
            ))}
          </div>
          <div className="menu-sep" />
          <Link role="menuitem" className="menu-item" href={`/w/${workspaceId}/ai-providers`} onClick={close}>
            <IconSettings size={16} /> AI providers
          </Link>
        </>
      )}
    </DropdownMenu>
  );
}
