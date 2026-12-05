// SPDX-License-Identifier: AGPL-3.0-or-later
// Types and helpers for the social pages (routers/social.py). Kept here so lib/types.ts stays untouched.

export type PlatformKey = "mastodon" | "bluesky" | "linkedin" | "x" | "facebook" | "instagram" | "youtube" | "tiktok";

export type SocialPlatform = {
  key: PlatformKey;
  label: string;
  auth: "oauth" | "instance_oauth" | "app_password";
  available: boolean;
  needs_admin_app: boolean;
  char_limit: number;
  max_images: number;
  max_videos: number;
  requires_media: boolean;
  link_card: boolean;
  metrics: boolean;
  notes: string;
  policy_choices: Record<string, string[]>;
};

export type AccountPolicy = {
  max_per_day: number;
  min_gap_minutes: number;
  autonomous: boolean;
  visibility?: string;
  privacy?: string;
};

export type SocialAccount = {
  id: string;
  workspace_id: string;
  platform: PlatformKey;
  platform_label: string;
  instance_url: string | null;
  handle: string;
  display_name: string;
  avatar_url: string | null;
  profile_url: string | null;
  status: "active" | "needs_reauth" | "disabled";
  last_error: string | null;
  policy: AccountPolicy;
  char_limit: number;
  created_at: string | null;
  updated_at: string | null;
};

export type PostStatus = "draft" | "pending_approval" | "scheduled" | "publishing" | "published" | "failed";
export type TargetStatus = "pending" | "publishing" | "published" | "failed" | "skipped";

export type Metrics = { likes?: number; reposts?: number; replies?: number; views?: number };

export type SocialTarget = {
  id: string;
  account_id: string;
  text: string;
  status: TargetStatus;
  attempts: number;
  external_id: string | null;
  url: string | null;
  error: string | null;
  result: Record<string, unknown>;
  published_at: string | null;
  metrics: Metrics;
  metrics_at: string | null;
};

export type TargetCheck = {
  account_id: string | null;
  platform?: PlatformKey;
  text?: string;
  characters?: number;
  limit?: number;
  problems: string[];
};

export type MediaRef = { asset_id: string; alt: string };

export type SocialPost = {
  id: string;
  workspace_id: string;
  body: string;
  hashtags: string[];
  link_url: string | null;
  media: MediaRef[];
  status: PostStatus;
  version?: number;
  scheduled_at: string | null;
  dry_run: boolean;
  via_api: boolean;
  submitted_by: string | null;
  submitted_at: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_comment: string | null;
  error: string | null;
  published_at: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  targets: SocialTarget[];
  checks?: TargetCheck[];
  scheduler_started?: boolean;
};

export type SocialSettings = {
  require_approval: boolean;
  paused: boolean;
  paused_at: string | null;
  paused_by: string | null;
  default_dry_run: boolean;
  brand_voice: string;
  counts?: Partial<Record<PostStatus, number>>;
};

export type LinkPreview = { url: string; title: string; description: string; image_url: string; site_name: string };

export type AssistVariant = { text: string; characters: number; limit: number; over_limit: boolean };
export type AssistSuggestion = { text: string; variants: Partial<Record<PlatformKey, AssistVariant>>; hashtags: string[] };

export type Analytics = {
  days: number;
  accounts: { account_id: string; posts: number; likes: number; reposts: number; replies: number; views: number }[];
  top: {
    post_id: string;
    account_id: string;
    platform: PlatformKey | null;
    handle: string | null;
    url: string | null;
    published_at: string | null;
    text: string;
    metrics: Metrics;
    engagement: number;
  }[];
  daily: Record<string, number>;
};

export const STATUS_LABEL: Record<PostStatus, string> = {
  draft: "Draft",
  pending_approval: "Waiting for approval",
  scheduled: "Scheduled",
  publishing: "Publishing",
  published: "Published",
  failed: "Failed",
};

export const STATUS_BADGE: Record<PostStatus, string> = {
  draft: "badge",
  pending_approval: "badge badge-warning",
  scheduled: "badge badge-info",
  publishing: "badge badge-accent",
  published: "badge badge-success",
  failed: "badge badge-danger",
};

export const TARGET_LABEL: Record<TargetStatus, string> = {
  pending: "Waiting",
  publishing: "Publishing",
  published: "Published",
  failed: "Failed",
  skipped: "Skipped",
};

export const EDITABLE: PostStatus[] = ["draft", "pending_approval", "scheduled"];

export const ASPECTS = ["1:1", "4:5", "9:16", "16:9", "1.91:1"] as const;
export type Aspect = (typeof ASPECTS)[number];

/** Local "YYYY-MM-DDTHH:mm" for <input type="datetime-local">. */
export function toLocalInput(iso: string | null | undefined): string {
  const d = iso ? new Date(iso) : new Date(Date.now() + 60 * 60 * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** A datetime-local value (the person's time zone) as an ISO timestamp. */
export function fromLocalInput(value: string): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

export function dayKey(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** When a post appears on the calendar: published time, else scheduled time. */
export function postTime(p: SocialPost): string | null {
  return p.published_at ?? p.scheduled_at;
}

export function totalMetrics(p: SocialPost): Required<Pick<Metrics, "likes" | "reposts" | "replies">> {
  const out = { likes: 0, reposts: 0, replies: 0 };
  for (const t of p.targets) {
    out.likes += t.metrics.likes ?? 0;
    out.reposts += t.metrics.reposts ?? 0;
    out.replies += t.metrics.replies ?? 0;
  }
  return out;
}

export const CONNECT_ERRORS: Record<string, string> = {
  expired: "The connection request expired or was started in another browser. Start again.",
  signed_out: "You were signed out (or signed in as someone else) during the connection. Sign in and start again.",
  cancelled: "The connection was cancelled on the platform.",
  failed: "The platform did not complete the connection. Try again; if it keeps failing, ask an administrator.",
  unavailable: "This platform is no longer available on this installation.",
  no_accounts: "No account of that kind was found on the platform (for Instagram, link a professional account to a Facebook Page).",
  forbidden: "Only workspace owners and admins can connect accounts.",
};
