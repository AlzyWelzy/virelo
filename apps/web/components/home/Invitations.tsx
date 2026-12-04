// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { formatDate } from "@/lib/format";
import { ROLE_LABELS, type Workspace } from "@/lib/types";
import type { Invitation } from "@/lib/workspaceui";
import { Alert } from "../ui";
import { IconMailOpen } from "../search/icons";

/** Open invitations addressed to the signed-in user, with Accept and Decline. Renders nothing when there are none. */
export function Invitations() {
  const { refreshWorkspaces, setWorkspaceId } = useApp();
  const router = useRouter();
  const [list, setList] = useState<Invitation[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setList(await api<Invitation[]>("/me/invitations"));
    } catch {
      setList([]); // invitations are optional on this page; other parts report connection problems
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const answer = async (inv: Invitation, accept: boolean) => {
    setBusy(inv.id);
    setError(null);
    try {
      if (accept) {
        const ws = await api<Workspace>(`/invitations/${inv.id}/accept`, { method: "POST" });
        await refreshWorkspaces();
        setWorkspaceId(ws.id);
        router.push(`/w/${ws.id}`);
      } else {
        await api(`/invitations/${inv.id}/decline`, { method: "POST" });
      }
      setList((l) => l?.filter((x) => x.id !== inv.id) ?? null);
    } catch (e) {
      setError(errorMessage(e));
      load();
    } finally {
      setBusy(null);
    }
  };

  if (!list || list.length === 0) return null;
  return (
    <section aria-labelledby="invites-title" className="card p-4">
      <h2 id="invites-title" className="flex items-center gap-2 text-base font-semibold">
        <IconMailOpen size={18} /> {list.length === 1 ? "You have an invitation" : `You have ${list.length} invitations`}
      </h2>
      {error ? (
        <Alert kind="danger" className="mt-3">
          {error}
        </Alert>
      ) : null}
      <ul className="mt-3 divide-y divide-border">
        {list.map((inv) => (
          <li key={inv.id} className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0 text-sm">
              <div className="font-semibold">{inv.workspace_name || "A workspace"}</div>
              <div className="text-muted">
                {inv.invited_by ? `${inv.invited_by.name || inv.invited_by.email} invited you` : "You were invited"} as{" "}
                {ROLE_LABELS[inv.role].toLowerCase()} · expires {formatDate(inv.expires_at)}
              </div>
            </div>
            <div className="flex shrink-0 gap-2">
              <button type="button" className="btn btn-secondary btn-sm" disabled={busy !== null} onClick={() => answer(inv, false)}>
                Decline
              </button>
              <button type="button" className="btn btn-primary btn-sm" disabled={busy !== null} onClick={() => answer(inv, true)} aria-busy={busy === inv.id}>
                {busy === inv.id ? <span className="spinner" aria-hidden="true" /> : null}
                Accept
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
