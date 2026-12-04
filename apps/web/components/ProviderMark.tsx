// SPDX-License-Identifier: AGPL-3.0-or-later
import type { SsoProviderKind } from "@/lib/types";

const LETTERS: Record<SsoProviderKind, string> = { google: "G", microsoft: "M", github: "GH", oidc: "ID" };

/** A neutral monogram for a sign-in provider (not a brand logo). */
export function ProviderMark({ kind, className = "" }: { kind: SsoProviderKind; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-flex h-5 min-w-5 items-center justify-center rounded-md bg-surface-3 px-1 text-[0.65rem] font-bold text-muted ${className}`}
    >
      {LETTERS[kind]}
    </span>
  );
}
