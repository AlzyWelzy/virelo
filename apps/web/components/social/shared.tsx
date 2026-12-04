// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import type { ReactNode } from "react";
import { STATUS_BADGE, STATUS_LABEL, type PlatformKey, type PostStatus, type SocialAccount } from "@/lib/social";

const MARK: Record<PlatformKey, { short: string; color: string }> = {
  mastodon: { short: "M", color: "#6364ff" },
  bluesky: { short: "B", color: "#1185fe" },
  linkedin: { short: "in", color: "#0a66c2" },
  x: { short: "X", color: "#111" },
  facebook: { short: "f", color: "#1877f2" },
  instagram: { short: "IG", color: "#c13584" },
  youtube: { short: "YT", color: "#ff0000" },
  tiktok: { short: "TT", color: "#25f4ee" },
};

/** A small coloured badge for a platform (no third-party logos are shipped). */
export function PlatformMark({ platform, size = 22 }: { platform: PlatformKey; size?: number }) {
  const m = MARK[platform];
  return (
    <span
      aria-hidden="true"
      className="inline-flex shrink-0 items-center justify-center rounded-md font-bold text-white"
      style={{ width: size, height: size, fontSize: size * 0.42, background: m.color, color: platform === "tiktok" ? "#111" : "#fff" }}
    >
      {m.short}
    </span>
  );
}

export function StatusBadge({ status }: { status: PostStatus }) {
  return <span className={STATUS_BADGE[status]}>{STATUS_LABEL[status]}</span>;
}

export function AccountLabel({ account, compact = false }: { account: SocialAccount; compact?: boolean }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-2">
      <PlatformMark platform={account.platform} size={compact ? 18 : 22} />
      <span className="min-w-0 truncate">
        <span className="font-medium">{account.display_name || account.handle}</span>
        {!compact && account.display_name ? <span className="ml-1.5 text-xs text-muted">{account.handle}</span> : null}
      </span>
    </span>
  );
}

/** Accessible on/off switch backed by a checkbox. */
export function Toggle({ checked, onChange, label, hint, disabled, id }: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: ReactNode;
  hint?: ReactNode;
  disabled?: boolean;
  id: string;
}) {
  return (
    <label htmlFor={id} className={`flex items-start gap-3 ${disabled ? "opacity-60" : "cursor-pointer"}`}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        className="mt-1 h-4 w-4 accent-[var(--accent)]"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="min-w-0">
        <span className="block text-sm font-medium">{label}</span>
        {hint ? <span className="mt-0.5 block text-xs text-muted">{hint}</span> : null}
      </span>
    </label>
  );
}

/** Characters used against a limit, coloured when it is close or over. */
export function CharCount({ used, limit }: { used: number; limit: number }) {
  const over = used > limit;
  const close = !over && used > limit * 0.9;
  return (
    <span className={`text-xs tabular-nums ${over ? "font-semibold text-danger" : close ? "text-warning" : "text-muted"}`}>
      {used} / {limit}
      <span className="sr-only">{over ? " characters, over the limit" : " characters"}</span>
    </span>
  );
}
