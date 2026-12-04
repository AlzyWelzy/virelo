// SPDX-License-Identifier: AGPL-3.0-or-later
// Community Hub types (routers/hub.py) and the multipart package upload.

import { toApiError } from "./api";
import type { Job } from "./types";

export type HubKind = "agent" | "automation" | "studio_template" | "video_template" | "brand_kit" | "prompt_library" | "knowledge";

export const KIND_LABELS: Record<HubKind, string> = {
  agent: "Agent",
  automation: "Automation",
  studio_template: "Studio template",
  video_template: "Video template",
  brand_kit: "Brand kit",
  prompt_library: "Prompt library",
  knowledge: "Knowledge collection",
};

export type InstalledItem = { kind: HubKind; key: string; name: string; target_id: string | null; action: string };

export type InstalledPackage = {
  id: string;
  workspace_id: string;
  name: string;
  version: string;
  licence: string;
  author: string;
  description: string;
  kinds: HubKind[];
  sha256: string;
  signer_fingerprint: string;
  signer_name: string;
  signer_trust: "own" | "trusted" | "tofu" | "blocked" | null;
  signature_status: "valid" | "unsigned" | "invalid";
  source_id: string | null;
  items: InstalledItem[];
  installed_at: string | null;
  updated_at: string | null;
  update: { version: string; source_id: string; source_name: string } | null;
};

export type HubSource = {
  id: string;
  url: string;
  name: string;
  enabled: boolean;
  is_default: boolean;
  status: "pending" | "ok" | "error";
  error: string;
  package_count: number;
  fetched_at: string | null;
};

export type IndexVersion = { version: string; size: number; min_virelo_version: string; signer: string; published_at: string };

export type IndexPackage = {
  name: string;
  description: string;
  author: string;
  licence: string;
  kinds: HubKind[];
  keywords: string[];
  homepage: string;
  latest: string;
  versions: IndexVersion[];
  source_id: string;
  source_name: string;
  installed_version: string | null;
  update_available: boolean;
};

export type ToolReview = { name: string; known: boolean; risk: string; category?: string; title?: string };

export type DiffRow = { field: string; before: unknown; after: unknown };

export type ItemAction = "create" | "rename" | "skip" | "replace";

export type AnalysisItem = {
  ref: string;
  kind: HubKind;
  kind_label: string;
  key: string;
  name: string;
  status: "new" | "conflict" | "unchanged" | "invalid";
  errors: string[];
  warnings: string[];
  review: {
    tools?: ToolReview[];
    sensitive_tools?: string[];
    dropped_tools?: string[];
    knowledge?: string | string[];
    secrets?: string[];
    secrets_missing?: string[];
    network_hosts?: string[];
    job_kinds?: string[];
    placeholders?: Record<string, string>;
    variables?: string[];
    fonts?: number;
    files_missing?: string[];
    documents?: number;
    web_pages?: string[];
    prompts?: number;
    media?: string;
  };
  conflict: { id: string; name: string; installed_by_this_package: boolean } | null;
  diff: DiffRow[];
  default_action: ItemAction;
  actions: ItemAction[];
};

export type SignatureInfo = {
  status: "valid" | "invalid" | "unsigned";
  fingerprint: string;
  short_fingerprint: string;
  public_key: string;
  publisher: string;
  publisher_name: string;
  problem: string;
  trust: "own" | "trusted" | "tofu" | "blocked" | "new" | null;
  signer_changed: boolean;
  previous_fingerprint: string;
  verified: boolean;
};

export type Analysis = {
  package: {
    name: string;
    version: string;
    licence: string;
    author: string;
    description: string;
    homepage: string;
    keywords: string[];
    kinds: HubKind[];
    min_virelo_version: string;
    created_at: string;
    generator: string;
    sha256: string;
    size: number;
  };
  licence_warnings: string[];
  signature: SignatureInfo;
  policy: { allowed: boolean; problems: string[] };
  installed: { version: string; installed_at: string | null } | null;
  is_update: boolean;
  version_change: number | null;
  items: AnalysisItem[];
  permissions: { tools: string[]; sensitive_tools: string[]; network_hosts: string[]; secrets: string[]; note?: string };
  requires: { acknowledge_unverified: boolean; accept_signer_change: boolean };
};

export type ImportResult = {
  items: { ref: string; kind: HubKind; key: string; name: string; action: string; target_id: string | null }[];
  warnings: string[];
  secrets_to_fill: { automation: string; name: string; allowed_hosts: string[] }[];
  documents_indexing: number;
};

export type HubImport = {
  id: string;
  workspace_id: string;
  status: "fetching" | "ready" | "applying" | "applied" | "failed" | "discarded";
  origin: "upload" | "index";
  source_id: string | null;
  source_url: string;
  filename: string;
  package_name: string;
  package_version: string;
  sha256: string;
  size_bytes: number;
  analysis: Analysis | Record<string, never>;
  decisions: Record<string, unknown>;
  result: ImportResult | Record<string, never>;
  error: string;
  job_id: string | null;
  job: Job | null;
  created_at: string | null;
  applied_at: string | null;
};

export const hasAnalysis = (a: HubImport["analysis"]): a is Analysis => Boolean(a && "package" in a);
export const hasResult = (r: HubImport["result"]): r is ImportResult => Boolean(r && "items" in r);

export type ExportableItem = { id: string; name: string; detail?: string; kind?: string };
export type Exportable = {
  agents: ExportableItem[];
  automations: ExportableItem[];
  video_templates: ExportableItem[];
  brand_kits: ExportableItem[];
  library_items: ExportableItem[];
  knowledge: ExportableItem[];
};

export type ExportOutput = {
  asset_id: string;
  url: string;
  name: string;
  size: number;
  sha256: string;
  signed: boolean;
  fingerprint: string;
  items: number;
  permissions: { tools: string[]; sensitive_tools: string[]; network_hosts: string[]; secrets: string[] };
  warnings: string[];
};

export type PackageFormat = {
  format: string;
  kinds: { kind: HubKind; label: string }[];
  licences: string[];
  max_package_bytes: number;
};

export type Prompt = { title: string; text: string; tags: string[] };

export type LibraryItem = {
  id: string;
  workspace_id: string;
  kind: "studio_template" | "prompt_library";
  slug: string;
  name: string;
  description: string;
  data: { media?: "image" | "video" | "speech"; params?: Record<string, string | number | boolean>; prompts?: Prompt[] };
  package_name: string;
  created_at: string | null;
  updated_at: string | null;
};

export function shortFingerprint(fp: string): string {
  if (!fp) return "";
  return (fp.slice(0, 32).match(/.{1,4}/g) ?? []).join(":");
}

/** Upload a .vpkg for an import preview. */
export async function uploadPackage(workspaceId: string, file: File): Promise<HubImport> {
  const form = new FormData();
  form.append("file", file, file.name);
  let res: Response;
  try {
    res = await fetch(`/api/workspaces/${workspaceId}/hub/imports`, {
      method: "POST",
      body: form,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  } catch {
    throw toApiError(0, null);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const err = toApiError(res.status, data);
    const problems = (data as { detail?: { problems?: string[] } } | null)?.detail?.problems;
    if (problems && problems.length > 1) err.message = `${err.message} (and ${problems.length - 1} more problem${problems.length > 2 ? "s" : ""}: ${problems.slice(1, 4).join("; ")})`;
    throw err;
  }
  return data as HubImport;
}
