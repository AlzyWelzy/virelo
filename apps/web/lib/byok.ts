// SPDX-License-Identifier: AGPL-3.0-or-later
// Bring-your-own-key external AI providers (docs/EXTERNAL_PROVIDERS.md). Off unless an administrator switches
// them on; the local model stays the default everywhere. Keys are write-only: the API returns a hint, never a key.

import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "./api";

export type ProviderKindId = "openai_compatible" | "openai" | "anthropic" | "google" | "mistral" | "openrouter";

export type ProviderKind = {
  kind: ProviderKindId;
  label: string;
  about: string;
  needs_base_url: boolean;
  key_required: boolean;
  endpoint: string | null;
  allowed: boolean;
};

export type ExternalModel = {
  id: string;
  provider_id: string;
  provider: string;
  kind: ProviderKindId;
  model: string;
  label: string;
  enabled: boolean;
  available: boolean;
  unavailable_reason: string | null;
  external: true;
};

export type AIProvider = {
  id: string;
  workspace_id: string;
  kind: ProviderKindId;
  kind_label: string;
  name: string;
  base_url: string | null;
  endpoint: string | null;
  key_set: boolean;
  key_hint: string | null;
  enabled: boolean;
  status: "untested" | "testing" | "ok" | "failed";
  last_error: string | null;
  last_tested_at: string | null;
  available_models: string[];
  usable: boolean;
  unavailable_reason: string | null;
  models: ExternalModel[];
  created_at: string | null;
  updated_at: string | null;
};

export type ProvidersResponse = {
  enabled: boolean;
  can_manage: boolean;
  kinds: ProviderKind[];
  default_model_id: string | null;
  providers: AIProvider[];
};

/** The model a run uses: the local model, or an external one (`external`). */
export type ModelChoice = {
  external: boolean;
  model_id: string | null;
  label: string;
  kind: ProviderKindId | null;
  provider: string | null;
  model: string;
  source: "conversation" | "agent" | "workspace" | "local";
  fallback_reason: string | null;
};

export type WorkspaceModels = {
  enabled: boolean;
  acknowledged: boolean;
  local: ModelChoice & { id: null };
  default_model_id: string | null;
  models: ExternalModel[];
};

/** "default": the workspace default (or the conversation's agent's model); "local"; or an external model id. */
export type ModelSelection = "default" | "local" | string;

export type ConversationModel = {
  selection: ModelSelection;
  effective: ModelChoice | null;
  /** Why the conversation's explicit choice cannot be used right now. */
  error: string | null;
};

export type ExternalAIStatus = {
  enabled: boolean;
  allowed_kinds: ProviderKindId[];
  kinds: ProviderKind[];
  acknowledged: boolean;
  local_model: string;
};

export const ACK_TEXT =
  "An external model runs on the provider's servers, not on this installation. When you use one, your messages, " +
  "the conversation history, the agent's instructions and tool results (including excerpts from files and " +
  "knowledge) are sent to that provider and are handled under its terms. Usage may be billed to the workspace's " +
  "account with that provider.";

export function modelOptionLabel(m: ExternalModel): string {
  return `${m.label} · ${m.provider}`;
}

/** The workspace's models for pickers, or null while loading. Errors are returned, not thrown. */
export function useWorkspaceModels(workspaceId: string | null) {
  const [data, setData] = useState<WorkspaceModels | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [key, setKey] = useState(0);
  useEffect(() => {
    if (!workspaceId) return;
    let off = false;
    setError(null);
    api<WorkspaceModels>(`/workspaces/${workspaceId}/ai-models`)
      .then((d) => !off && setData(d))
      .catch((e) => {
        if (off) return;
        setData(null);
        setError(errorMessage(e));
      });
    return () => {
      off = true;
    };
  }, [workspaceId, key]);
  const reload = useCallback(() => setKey((k) => k + 1), []);
  return { data, error, reload };
}

export async function acknowledgeExternalAI(): Promise<void> {
  await api("/external-ai/acknowledge", { method: "POST" });
}
