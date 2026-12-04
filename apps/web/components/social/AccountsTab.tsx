// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { PlatformKey, SocialAccount, SocialPlatform, SocialSettings } from "@/lib/social";
import { IconExternal, IconPlus, IconTrash } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, Field, Section, SubmitButton } from "../ui";
import { IconMegaphone } from "./icons";
import { AccountLabel, PlatformMark, Toggle } from "./shared";
import type { SocialCtx } from "./SocialPage";

/* ------------------------------------------------------------------ connect */

function ConnectDialog({ ctx, open, onClose }: { ctx: SocialCtx; open: boolean; onClose: () => void }) {
  const [platform, setPlatform] = useState<PlatformKey | null>(null);
  const [instance, setInstance] = useState("");
  const [token, setToken] = useState("");
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [pds, setPds] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setPlatform(null);
    setInstance("");
    setToken("");
    setHandle("");
    setPassword("");
    setPds("");
    setError(null);
    setBusy(false);
  }, [open]);

  const chosen = ctx.platforms.find((p) => p.key === platform) ?? null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!chosen) return;
    setBusy(true);
    setError(null);
    const body: Record<string, string> = { platform: chosen.key };
    if (chosen.key === "mastodon") {
      body.instance_url = instance.trim();
      if (token.trim()) body.access_token = token.trim();
    }
    if (chosen.key === "bluesky") {
      body.handle = handle.trim();
      body.app_password = password.trim();
      if (pds.trim()) body.instance_url = pds.trim();
    }
    try {
      const r = await api<{ accounts?: SocialAccount[]; authorize_url?: string }>(`/workspaces/${ctx.ws.id}/social/accounts/connect`, { body });
      if (r.authorize_url) {
        window.location.assign(r.authorize_url); // the platform sends the browser back to this page
        return;
      }
      await ctx.reload();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onClose={() => !busy && onClose()} wide title="Connect an account" description="Credentials are stored encrypted and never shown again.">
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <fieldset>
          <legend className="label">Platform</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {ctx.platforms.map((p) => (
              <PlatformOption key={p.key} p={p} checked={platform === p.key} onPick={() => setPlatform(p.key)} />
            ))}
          </div>
        </fieldset>
        {chosen?.key === "mastodon" ? (
          <>
            <Field label="Server" htmlFor="sc-instance" hint="Your Mastodon (or compatible) server, for example mastodon.social.">
              <input id="sc-instance" className="input" value={instance} onChange={(e) => setInstance(e.target.value)} placeholder="mastodon.social" required maxLength={300} autoComplete="off" />
            </Field>
            <Field
              label="Access token (optional)"
              htmlFor="sc-token"
              hint="Leave empty to sign in on the server. Or paste a token from the server's Preferences → Development, with the scopes read:accounts, read:statuses, write:media and write:statuses."
            >
              <input id="sc-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" maxLength={500} />
            </Field>
          </>
        ) : null}
        {chosen?.key === "bluesky" ? (
          <>
            <Field label="Handle" htmlFor="sc-handle">
              <input id="sc-handle" className="input" value={handle} onChange={(e) => setHandle(e.target.value)} placeholder="you.bsky.social" required maxLength={300} autoComplete="off" />
            </Field>
            <Field label="App password" htmlFor="sc-pw" hint="Create one in Bluesky under Settings → Privacy and security → App passwords. Never use your main password.">
              <input id="sc-pw" className="input font-mono" type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="xxxx-xxxx-xxxx-xxxx" required autoComplete="off" maxLength={200} />
            </Field>
            <Field label="Server (optional)" htmlFor="sc-pds" hint="Only for a self-hosted PDS. Default: bsky.social.">
              <input id="sc-pds" className="input" value={pds} onChange={(e) => setPds(e.target.value)} placeholder="https://bsky.social" maxLength={300} autoComplete="off" />
            </Field>
          </>
        ) : null}
        {chosen && chosen.auth === "oauth" ? (
          <p className="text-sm text-muted">
            You&apos;ll sign in on {chosen.label} and come back here.
            {chosen.key === "facebook" || chosen.key === "instagram" ? " Every Page (or linked Instagram professional account) you allow is added." : ""}
          </p>
        ) : null}
        {chosen?.notes ? <p className="hint">{chosen.notes}</p> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!chosen || !chosen.available}>
            {chosen && chosen.auth !== "app_password" && !(chosen.key === "mastodon" && token.trim()) ? "Continue" : "Connect"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function PlatformOption({ p, checked, onPick }: { p: SocialPlatform; checked: boolean; onPick: () => void }) {
  return (
    <label
      className={`flex gap-2.5 rounded-xl border p-3 text-sm ${!p.available ? "cursor-not-allowed opacity-60" : "cursor-pointer"} ${checked ? "border-accent bg-accent-soft/50" : "border-border bg-surface hover:bg-surface-2"}`}
    >
      <input type="radio" name="sc-platform" className="mt-1" checked={checked} disabled={!p.available} onChange={onPick} />
      <PlatformMark platform={p.key} />
      <span className="min-w-0">
        <span className="block font-semibold">{p.label}</span>
        <span className="mt-0.5 block text-xs text-muted">
          {p.available ? (p.needs_admin_app ? "Set up by your administrator" : "Ready to use") : "Not set up on this installation"}
        </span>
      </span>
    </label>
  );
}

/* ------------------------------------------------------------------ account settings */

function AccountDialog({ ctx, account, onClose }: { ctx: SocialCtx; account: SocialAccount | null; onClose: () => void }) {
  const [maxPerDay, setMaxPerDay] = useState("25");
  const [gap, setGap] = useState("0");
  const [autonomous, setAutonomous] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const platform = ctx.platforms.find((p) => p.key === account?.platform);

  useEffect(() => {
    if (!account) return;
    setMaxPerDay(String(account.policy.max_per_day));
    setGap(String(account.policy.min_gap_minutes));
    setAutonomous(account.policy.autonomous);
    setEnabled(account.status !== "disabled");
    const c: Record<string, string> = {};
    for (const k of Object.keys(platform?.policy_choices ?? {})) {
      const v = (account.policy as Record<string, unknown>)[k];
      if (typeof v === "string") c[k] = v;
    }
    setChoices(c);
    setError(null);
    setBusy(false);
  }, [account, platform]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!account) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/social/accounts/${account.id}`, {
        method: "PATCH",
        body: { max_per_day: Number(maxPerDay), min_gap_minutes: Number(gap), autonomous, enabled, ...choices },
      });
      await ctx.reload();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog open={account !== null} onClose={() => !busy && onClose()} title={account ? `Settings for ${account.handle}` : "Account settings"}>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Posts per day" htmlFor="sa-max" hint="Over any 24 hours. Extra posts wait.">
            <input id="sa-max" className="input" type="number" min={1} max={500} value={maxPerDay} onChange={(e) => setMaxPerDay(e.target.value)} required />
          </Field>
          <Field label="Minutes between posts" htmlFor="sa-gap">
            <input id="sa-gap" className="input" type="number" min={0} max={1440} value={gap} onChange={(e) => setGap(e.target.value)} required />
          </Field>
        </div>
        {Object.entries(platform?.policy_choices ?? {}).map(([k, opts]) => (
          <Field key={k} label={k === "visibility" ? "Visibility" : "Privacy"} htmlFor={`sa-${k}`}>
            <select id={`sa-${k}`} className="select" value={choices[k] ?? opts[0]} onChange={(e) => setChoices({ ...choices, [k]: e.target.value })}>
              {opts.map((o) => (
                <option key={o} value={o}>
                  {o.replace(/_/g, " ").toLowerCase()}
                </option>
              ))}
            </select>
          </Field>
        ))}
        <Toggle
          id="sa-auto"
          checked={autonomous}
          onChange={setAutonomous}
          label="Allow automations and agents to publish without approval"
          hint="Posts created with an API key (automations, agents, scripts) otherwise wait for a person to approve them."
        />
        <Toggle id="sa-enabled" checked={enabled} onChange={setEnabled} label="Enabled" hint="A disabled account is skipped; its posts fail with a clear reason." />
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy}>Save</SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ workspace settings */

function WorkspaceSettings({ ctx }: { ctx: SocialCtx }) {
  const [voice, setVoice] = useState(ctx.settings.brand_voice);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const patch = async (body: Partial<SocialSettings>) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const s = await api<SocialSettings>(`/workspaces/${ctx.ws.id}/social/settings`, { method: "PATCH", body });
      ctx.setSettings({ ...ctx.settings, ...s });
      setSaved(true);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Workspace rules" description={ctx.manager ? "Owners and admins decide how this workspace publishes." : "Set by the workspace's owners and admins."}>
      <div className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Toggle
          id="ss-approval"
          checked={ctx.settings.require_approval}
          disabled={!ctx.manager || busy}
          onChange={(v) => patch({ require_approval: v })}
          label="Require approval"
          hint="Posts scheduled by members wait until an owner or admin approves them. Approvers are notified."
        />
        <Toggle
          id="ss-dry"
          checked={ctx.settings.default_dry_run}
          disabled={!ctx.manager || busy}
          onChange={(v) => patch({ default_dry_run: v })}
          label="New posts are dry runs"
          hint="A dry run goes through scheduling, approval and checks, and records what would be sent, without publishing."
        />
        <Field label="Brand voice" htmlFor="ss-voice" hint="Used by AI assist when drafting and rewriting posts.">
          <textarea
            id="ss-voice"
            className="textarea min-h-24"
            value={voice}
            maxLength={4000}
            disabled={!ctx.manager}
            onChange={(e) => {
              setVoice(e.target.value);
              setSaved(false);
            }}
            placeholder="e.g. Friendly and plain. Short sentences. No hype words. We say 'we', not 'the company'."
          />
        </Field>
        {ctx.manager ? (
          <div className="flex items-center justify-end gap-3">
            {saved ? <span className="text-sm text-muted" role="status">Saved</span> : null}
            <button type="button" className="btn btn-secondary" disabled={busy || voice === ctx.settings.brand_voice} onClick={() => patch({ brand_voice: voice })}>
              Save brand voice
            </button>
          </div>
        ) : null}
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ tab */

export function AccountsTab({ ctx }: { ctx: SocialCtx }) {
  const [connectOpen, setConnectOpen] = useState(false);
  const [editing, setEditing] = useState<SocialAccount | null>(null);
  const [removing, setRemoving] = useState<SocialAccount | null>(null);

  const remove = async () => {
    if (!removing) return;
    await api(`/social/accounts/${removing.id}`, { method: "DELETE" });
    await ctx.reload();
  };

  return (
    <div className="flex flex-col gap-5">
      <Section
        title="Connected accounts"
        description="Every account here can be chosen in the composer by anyone who can write in this workspace."
      >
        {ctx.accounts.length === 0 ? (
          <EmptyState
            icon={<IconMegaphone size={22} />}
            title="No accounts yet"
            action={
              ctx.manager ? (
                <button type="button" className="btn btn-primary" onClick={() => setConnectOpen(true)}>
                  <IconPlus size={16} /> Connect an account
                </button>
              ) : null
            }
          >
            {ctx.manager ? "Connect Mastodon or Bluesky now; other platforms need an administrator to set them up first." : "Only owners and admins can connect accounts."}
          </EmptyState>
        ) : (
          <ul className="flex flex-col divide-y divide-border">
            {ctx.accounts.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-3 py-3">
                <div className="min-w-0 flex-1">
                  <AccountLabel account={a} />
                  <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
                    <span>{a.platform_label}</span>
                    {a.instance_url ? <span>{a.instance_url.replace(/^https?:\/\//, "")}</span> : null}
                    <span>
                      {a.policy.max_per_day}/day{a.policy.min_gap_minutes ? `, ${a.policy.min_gap_minutes} min apart` : ""}
                    </span>
                    {a.policy.autonomous ? <span>automations may publish</span> : null}
                    <span>connected {relativeTime(a.created_at)}</span>
                  </div>
                  {a.status !== "active" ? (
                    <p className={`mt-1 text-xs ${a.status === "needs_reauth" ? "text-danger" : "text-muted"}`}>
                      {a.status === "needs_reauth" ? `Needs to be reconnected${a.last_error ? `: ${a.last_error}` : "."}` : "Disabled"}
                    </p>
                  ) : null}
                </div>
                <div className="flex items-center gap-1.5">
                  {a.status === "needs_reauth" ? <span className="badge badge-danger">Reconnect</span> : a.status === "disabled" ? <span className="badge">Disabled</span> : <span className="badge badge-success">Active</span>}
                  {a.profile_url ? (
                    <a className="icon-btn" href={a.profile_url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${a.handle} on ${a.platform_label}`}>
                      <IconExternal size={16} />
                    </a>
                  ) : null}
                  {ctx.manager ? (
                    <>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(a)}>
                        Settings
                      </button>
                      <button type="button" className="icon-btn" onClick={() => setRemoving(a)} aria-label={`Remove ${a.handle}`}>
                        <IconTrash size={16} />
                      </button>
                    </>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        )}
        {ctx.manager && ctx.accounts.length > 0 ? (
          <div className="mt-4 flex justify-end">
            <button type="button" className="btn btn-secondary" onClick={() => setConnectOpen(true)}>
              <IconPlus size={16} /> Connect an account
            </button>
          </div>
        ) : null}
      </Section>
      <WorkspaceSettings ctx={ctx} />
      <ConnectDialog ctx={ctx} open={connectOpen} onClose={() => setConnectOpen(false)} />
      <AccountDialog ctx={ctx} account={editing} onClose={() => setEditing(null)} />
      <ConfirmDialog open={removing !== null} onClose={() => setRemoving(null)} onConfirm={remove} title={`Remove ${removing?.handle ?? "account"}?`} confirmLabel="Remove" danger>
        Virelo forgets its credentials and asks {removing?.platform_label ?? "the platform"} to revoke them. Posts already published stay
        on the platform. Scheduled posts that only went to this account return to drafts.
      </ConfirmDialog>
    </div>
  );
}

