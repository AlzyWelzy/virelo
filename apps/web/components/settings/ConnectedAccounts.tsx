// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDate, relativeTime } from "@/lib/format";
import type { LinkedIdentity, SsoProvider } from "@/lib/types";
import { IconLink } from "../icons";
import { ProviderMark } from "../ProviderMark";
import { Alert, ConfirmDialog, ErrorState, Section } from "../ui";

const LINK_ERRORS: Record<string, string> = {
  already_linked: "That account is already connected to a different Virelo account.",
  not_signed_in: "Your session changed while connecting. Sign in and try again.",
  expired: "Connecting took too long or was finished in another browser. Try again.",
  cancelled: "You cancelled connecting the account.",
  domain_not_allowed: "Accounts from that email domain can't be connected to this provider here.",
  provider_unavailable: "That provider isn't available any more.",
  sso_failed: "Connecting the account didn't work. Try again later.",
};

export function ConnectedAccounts() {
  const params = useSearchParams();
  const linked = params.get("linked");
  const linkError = params.get("link_error");
  const [providers, setProviders] = useState<SsoProvider[] | null>(null);
  const [identities, setIdentities] = useState<LinkedIdentity[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [removing, setRemoving] = useState<LinkedIdentity | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const [p, i] = await Promise.all([api<SsoProvider[]>("/auth/sso/providers"), api<LinkedIdentity[]>("/auth/identities")]);
      setProviders(p);
      setIdentities(i);
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (linked || linkError) document.getElementById("connected-accounts")?.scrollIntoView({ block: "start" });
  }, [linked, linkError]);

  const connect = async (slug: string) => {
    setBusy(slug);
    setError(null);
    try {
      const { url } = await api<{ url: string }>("/auth/identities/link", { body: { provider: slug } });
      window.location.href = url;
    } catch (e) {
      setError(errorMessage(e));
      setBusy(null);
    }
  };

  // Nothing to show when no provider is configured and nothing is linked.
  if (providers && identities && providers.length === 0 && identities.length === 0 && !linkError) return null;

  const linkedName = providers?.find((p) => p.slug === linked)?.display_name ?? linked;

  return (
    <Section
      id="connected-accounts"
      title="Connected accounts"
      description="Sign in to Virelo with an account from another provider. Two-factor authentication still applies."
    >
      <div className="flex flex-col gap-4">
        {linked ? <Alert kind="success">{linkedName} is connected. You can now use it to sign in.</Alert> : null}
        {linkError ? <Alert kind="danger">{LINK_ERRORS[linkError] ?? LINK_ERRORS.sso_failed}</Alert> : null}
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {loadError ? (
          <ErrorState title="Couldn't load connected accounts" message={loadError} onRetry={load} className="py-6" />
        ) : !providers || !identities ? (
          <div className="skeleton h-14" role="status" aria-label="Loading connected accounts" />
        ) : (
          <>
            {identities.length ? (
              <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
                {identities.map((i) => (
                  <li key={i.id} className="flex items-center gap-3 px-4 py-3">
                    {i.provider ? <ProviderMark kind={i.provider.kind} className="h-9 min-w-9 text-xs" /> : <IconLink size={18} />}
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-semibold">{i.provider?.display_name ?? "Disabled provider"}</div>
                      <div className="mt-0.5 truncate text-xs text-muted">
                        {i.email || i.display_name || "No email shared"} · Connected {formatDate(i.created_at)}
                        {i.last_login_at ? ` · Last used ${relativeTime(i.last_login_at)}` : ""}
                      </div>
                    </div>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRemoving(i)}>
                      Disconnect
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
            {providers.length ? (
              <div className="flex flex-wrap gap-2">
                {providers.map((p) => (
                  <button key={p.slug} type="button" className="btn btn-secondary" disabled={busy !== null} onClick={() => connect(p.slug)}>
                    {busy === p.slug ? <span className="spinner" aria-hidden="true" /> : <ProviderMark kind={p.kind} />}
                    Connect {p.display_name}
                  </button>
                ))}
              </div>
            ) : null}
          </>
        )}
      </div>
      <ConfirmDialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        title={`Disconnect ${removing?.provider?.display_name ?? "this account"}?`}
        confirmLabel="Disconnect"
        danger
        onConfirm={async () => {
          if (!removing) return;
          await api(`/auth/identities/${removing.id}`, { method: "DELETE" });
          await load();
        }}
      >
        You won&apos;t be able to sign in with it any more. You can connect it again later.
      </ConfirmDialog>
    </Section>
  );
}
