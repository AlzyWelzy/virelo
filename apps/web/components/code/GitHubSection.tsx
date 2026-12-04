// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { GitHubStatus } from "@/lib/coding";
import { formatDate, relativeTime } from "@/lib/format";
import { PasswordInput } from "../PasswordInput";
import { Alert, ConfirmDialog, Field, LoadingState, Section, SubmitButton } from "../ui";

/** Account settings: connect GitHub with a fine-grained personal access token (stored encrypted, never shown again). */
export function GitHubSection() {
  const [st, setSt] = useState<GitHubStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);

  const load = useCallback(async () => {
    try {
      setSt(await api<GitHubStatus>("/code/github"));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const connect = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/code/github", { method: "PUT", body: { token: token.trim() } });
      setToken("");
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (st && !st.enabled && !st.connected) return null; // integration switched off: nothing to show
  return (
    <Section id="github" title="GitHub" description="Clone private repositories, push branches and open pull requests from code projects.">
      {error ? <Alert kind="danger" className="mb-4">{error}</Alert> : null}
      {!st ? (
        <LoadingState label="Loading…" />
      ) : st.connected ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-sm">
            Connected as <strong>{st.login}</strong> with token <code>{st.token_hint}</code>
            <span className="block text-xs text-muted">
              Added {formatDate(st.connected_at)}
              {st.last_used_at ? ` · last used ${relativeTime(st.last_used_at)}` : ""}
            </span>
          </div>
          <button type="button" className="btn btn-danger-ghost" onClick={() => setDisconnecting(true)}>
            Disconnect
          </button>
        </div>
      ) : (
        <form onSubmit={connect} className="flex flex-col gap-3">
          <p className="text-sm text-muted">
            Create a <strong>fine-grained personal access token</strong> on GitHub (Settings → Developer settings) limited to the repositories you want to use, with
            <em> Contents: read and write</em> and <em>Pull requests: read and write</em>. Virelo stores it encrypted and never shows it again.
          </p>
          <Field label="Personal access token" htmlFor="gh-token">
            <PasswordInput id="gh-token" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" required placeholder="github_pat_…" />
          </Field>
          <div>
            <SubmitButton busy={busy} disabled={token.trim().length < 20}>
              Connect GitHub
            </SubmitButton>
          </div>
        </form>
      )}
      <ConfirmDialog
        open={disconnecting}
        onClose={() => setDisconnecting(false)}
        danger
        title="Disconnect GitHub?"
        confirmLabel="Disconnect"
        onConfirm={async () => {
          await api("/code/github", { method: "DELETE" });
          await load();
        }}
      >
        The token is deleted from this server. Revoke it on GitHub too if you no longer need it.
      </ConfirmDialog>
    </Section>
  );
}
