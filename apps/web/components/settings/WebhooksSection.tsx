// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import type { Webhook, WebhookDelivery, WebhookDeliveryStatus, WebhookEventType, Workspace } from "@/lib/types";
import { IconActivity, IconChevronDown, IconChevronRight, IconDots, IconLink, IconPlus, IconRefresh, IconSend } from "../icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, DropdownMenu, EmptyState, ErrorState, Field, Section, SubmitButton } from "../ui";

const STATUS_BADGE: Record<WebhookDeliveryStatus, string> = {
  pending: "badge-info",
  retrying: "badge-warning",
  succeeded: "badge-success",
  failed: "badge-danger",
  cancelled: "",
};

const GROUP_LABELS: Record<string, string> = {
  run: "Chat runs",
  job: "Jobs",
  asset: "Files",
  knowledge: "Knowledge",
};

/** Event types grouped by their first segment ("job.succeeded" -> "job"); webhook.ping is not subscribable. */
function groupTypes(types: WebhookEventType[]): { prefix: string; types: WebhookEventType[] }[] {
  const groups = new Map<string, WebhookEventType[]>();
  for (const t of types) {
    if (t.type === "webhook.ping") continue;
    const prefix = t.type.split(".")[0] ?? t.type;
    groups.set(prefix, [...(groups.get(prefix) ?? []), t]);
  }
  return [...groups.entries()].map(([prefix, ts]) => ({ prefix, types: ts }));
}

function describeEvents(events: string[]): string {
  if (events.includes("*")) return "All events";
  return events.join(", ");
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

/* ------------------------------------------------------------------ create / edit */

function HookDialog({ open, onClose, ws, hook, eventTypes, onSaved }: {
  open: boolean;
  onClose: () => void;
  ws: Workspace;
  hook: Webhook | null;
  eventTypes: WebhookEventType[];
  onSaved: (h: Webhook) => void;
}) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [all, setAll] = useState(true);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const groups = useMemo(() => groupTypes(eventTypes), [eventTypes]);

  useEffect(() => {
    if (!open) return;
    setName(hook?.name ?? "");
    setUrl(hook?.url ?? "");
    const ev = hook?.events ?? ["*"];
    setAll(ev.includes("*"));
    setSelected(new Set(ev.filter((e) => e !== "*")));
    setError(null);
    setBusy(false);
  }, [open, hook]);

  const toggle = (value: string) =>
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(value)) next.delete(value);
      else next.add(value);
      return next;
    });

  const events = all ? ["*"] : [...selected];

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!all && selected.size === 0) {
      setError("Choose at least one event, or subscribe to all events.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const body = { name: name.trim(), url: url.trim(), events };
      const saved = hook
        ? await api<Webhook>(`/webhooks/${hook.id}`, { method: "PATCH", body })
        : await api<Webhook>(`/workspaces/${ws.id}/webhooks`, { method: "POST", body });
      onSaved(saved);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={() => !busy && onClose()}
      wide
      title={hook ? "Edit webhook" : "Add a webhook"}
      description="Virelo sends a signed HTTPS POST to this URL when a chosen event happens in this workspace."
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-5">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Endpoint URL" htmlFor="hook-url" hint="Must be reachable from the internet. Private and internal addresses are refused.">
          <input
            id="hook-url"
            className="input font-mono"
            type="url"
            inputMode="url"
            placeholder="https://hooks.example.com/virelo"
            value={url}
            maxLength={2000}
            onChange={(e) => setUrl(e.target.value)}
            required
            autoFocus
          />
        </Field>
        <Field label="Name (optional)" htmlFor="hook-name">
          <input id="hook-name" className="input" value={name} maxLength={200} placeholder="CI notifications" onChange={(e) => setName(e.target.value)} />
        </Field>
        <fieldset className="flex flex-col gap-2">
          <legend className="label">Events</legend>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input type="radio" name="hook-scope" className="h-4 w-4 accent-[var(--accent)]" checked={all} onChange={() => setAll(true)} />
            All events, including types added in later versions
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input type="radio" name="hook-scope" className="h-4 w-4 accent-[var(--accent)]" checked={!all} onChange={() => setAll(false)} />
            Only the events I choose
          </label>
          {!all ? (
            <div className="mt-1 grid gap-3 rounded-xl border border-border bg-surface-2 p-3 sm:grid-cols-2">
              {groups.map((g) => {
                const wildcard = `${g.prefix}.*`;
                const whole = selected.has(wildcard);
                return (
                  <div key={g.prefix} className="flex flex-col gap-1.5">
                    <label className="flex cursor-pointer items-center gap-2 text-sm font-semibold">
                      <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={whole} onChange={() => toggle(wildcard)} />
                      {GROUP_LABELS[g.prefix] ?? g.prefix} <span className="font-mono text-xs font-normal text-muted">{wildcard}</span>
                    </label>
                    {g.types.map((t) => (
                      <label key={t.type} className={`flex items-start gap-2 pl-6 text-sm ${whole ? "opacity-60" : "cursor-pointer"}`} title={t.description}>
                        <input
                          type="checkbox"
                          className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]"
                          checked={whole || selected.has(t.type)}
                          disabled={whole}
                          onChange={() => toggle(t.type)}
                        />
                        <span className="min-w-0">
                          <span className="block font-mono text-xs">{t.type}</span>
                          <span className="block text-xs text-muted">{t.description}</span>
                        </span>
                      </label>
                    ))}
                  </div>
                );
              })}
              {[...selected]
                .filter((s) => !groups.some((g) => s === `${g.prefix}.*` || g.types.some((t) => t.type === s)))
                .map((s) => (
                  <label key={s} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked onChange={() => toggle(s)} />
                    <span className="font-mono text-xs">{s}</span>
                  </label>
                ))}
            </div>
          ) : null}
        </fieldset>
        <div className="flex justify-end gap-2 border-t border-border pt-4">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!url.trim()}>
            {hook ? "Save changes" : "Add webhook"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ deliveries */

function DeliveryDetail({ id }: { id: string }) {
  const [d, setD] = useState<WebhookDelivery | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api<WebhookDelivery>(`/webhook-deliveries/${id}`)
      .then((x) => live && setD(x))
      .catch((e) => live && setError(errorMessage(e)));
    return () => {
      live = false;
    };
  }, [id]);
  if (error) return <Alert kind="danger">{error}</Alert>;
  if (!d) return <div className="skeleton h-24" role="status" aria-label="Loading delivery" />;
  return (
    <div className="flex flex-col gap-3 text-xs">
      <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
        <div>
          <dt className="inline text-muted">Event id: </dt>
          <dd className="inline font-mono">{d.event_id ?? "—"}</dd>
        </div>
        <div>
          <dt className="inline text-muted">Delivery id: </dt>
          <dd className="inline font-mono">{d.id}</dd>
        </div>
        <div>
          <dt className="inline text-muted">Last attempt: </dt>
          <dd className="inline">{formatDateTime(d.last_attempt_at)}</dd>
        </div>
        <div>
          <dt className="inline text-muted">{d.status === "retrying" ? "Next attempt: " : "Finished: "}</dt>
          <dd className="inline">{formatDateTime(d.status === "retrying" ? d.next_attempt_at : d.finished_at)}</dd>
        </div>
        {d.redelivery_of ? (
          <div className="sm:col-span-2">
            <dt className="inline text-muted">Redelivery of: </dt>
            <dd className="inline font-mono">{d.redelivery_of}</dd>
          </div>
        ) : null}
      </dl>
      {d.error ? <Alert kind="danger">{d.error}</Alert> : null}
      <div>
        <div className="mb-1 font-semibold">Payload</div>
        <pre className="scroll-thin max-h-56 overflow-auto rounded-lg border border-border bg-surface-2 p-3 font-mono text-xs">
          {JSON.stringify(d.payload ?? null, null, 2)}
        </pre>
      </div>
      <div>
        <div className="mb-1 font-semibold">Response {d.response_status !== null ? `(HTTP ${d.response_status})` : ""}</div>
        <pre className="scroll-thin max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-border bg-surface-2 p-3 font-mono text-xs">
          {d.response_body || "(empty)"}
        </pre>
      </div>
    </div>
  );
}

function DeliveriesDialog({ hook, onClose }: { hook: Webhook | null; onClose: () => void }) {
  const [items, setItems] = useState<WebhookDelivery[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<"" | WebhookDeliveryStatus>("");
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [redelivering, setRedelivering] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const PAGE = 25;

  const load = useCallback(async () => {
    if (!hook) return;
    setError(null);
    try {
      const qs = new URLSearchParams({ limit: String(PAGE) });
      if (status) qs.set("status", status);
      const list = await api<WebhookDelivery[]>(`/webhooks/${hook.id}/deliveries?${qs}`);
      setItems(list);
      setMore(list.length === PAGE);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [hook, status]);

  useEffect(() => {
    if (!hook) return;
    setItems(null);
    setOpen(null);
    setNotice(null);
    load();
  }, [hook, load]);

  // Refresh while something is still in flight.
  const inFlight = items?.some((d) => d.status === "pending" || d.status === "retrying") ?? false;
  useEffect(() => {
    if (!hook || !inFlight) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [hook, inFlight, load]);

  const loadMore = async () => {
    if (!hook || !items?.length) return;
    setLoadingMore(true);
    try {
      const qs = new URLSearchParams({ limit: String(PAGE), before: items[items.length - 1]!.created_at ?? "" });
      if (status) qs.set("status", status);
      const list = await api<WebhookDelivery[]>(`/webhooks/${hook.id}/deliveries?${qs}`);
      setItems([...items, ...list]);
      setMore(list.length === PAGE);
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    } finally {
      setLoadingMore(false);
    }
  };

  const redeliver = async (d: WebhookDelivery) => {
    setRedelivering(d.id);
    setNotice(null);
    try {
      await api<WebhookDelivery>(`/webhook-deliveries/${d.id}/redeliver`, { method: "POST" });
      setNotice({ kind: "success", text: `Sent ${d.event_type} again. The new delivery is at the top of the list.` });
      await load();
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    } finally {
      setRedelivering(null);
    }
  };

  return (
    <Dialog
      open={hook !== null}
      onClose={onClose}
      wide
      title="Recent deliveries"
      description={hook ? <span className="break-all font-mono text-xs">{hook.url}</span> : undefined}
    >
      <div className="flex flex-col gap-3 pb-5">
        <div className="flex items-center gap-2">
          <label htmlFor="delivery-status" className="sr-only">
            Filter by status
          </label>
          <select
            id="delivery-status"
            className="select select-sm w-40"
            value={status}
            onChange={(e) => setStatus(e.target.value as "" | WebhookDeliveryStatus)}
          >
            <option value="">All statuses</option>
            <option value="succeeded">Succeeded</option>
            <option value="failed">Failed</option>
            <option value="retrying">Retrying</option>
            <option value="pending">Pending</option>
            <option value="cancelled">Cancelled</option>
          </select>
          <button type="button" className="btn btn-ghost btn-sm" onClick={load}>
            <IconRefresh size={14} /> Refresh
          </button>
        </div>
        {hook && !hook.active ? (
          <Alert kind="warning">This webhook is disabled. Enable it to redeliver events.</Alert>
        ) : null}
        {notice ? <Alert kind={notice.kind}>{notice.text}</Alert> : null}
        {error ? (
          <ErrorState title="Couldn't load deliveries" message={error} onRetry={load} className="py-6" />
        ) : !items ? (
          <div className="space-y-2" role="status" aria-label="Loading deliveries">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-11" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <EmptyState icon={<IconActivity size={22} />} title={status ? "No deliveries with this status" : "No deliveries yet"}>
            Deliveries appear here when a subscribed event happens. Use <span className="font-semibold">Send test event</span> to try the endpoint now.
          </EmptyState>
        ) : (
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
            {items.map((d) => (
              <li key={d.id}>
                <div className="flex items-center gap-2 px-3 py-2">
                  <button
                    type="button"
                    className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    aria-expanded={open === d.id}
                    onClick={() => setOpen(open === d.id ? null : d.id)}
                  >
                    {open === d.id ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                    <span className={`badge ${STATUS_BADGE[d.status]}`}>{d.status}</span>
                    <span className="truncate font-mono text-xs">{d.event_type}</span>
                    <span className="ml-auto shrink-0 text-xs text-muted">
                      {d.response_status !== null ? `HTTP ${d.response_status} · ` : ""}
                      {d.attempts}/{d.max_attempts} {d.max_attempts === 1 ? "attempt" : "attempts"}
                      {d.duration_ms !== null ? ` · ${d.duration_ms} ms` : ""} · {relativeTime(d.created_at)}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm shrink-0"
                    disabled={!hook?.active || redelivering !== null || d.status === "pending" || d.status === "retrying"}
                    onClick={() => redeliver(d)}
                  >
                    {redelivering === d.id ? <span className="spinner" aria-hidden="true" /> : null}
                    Redeliver
                  </button>
                </div>
                {open === d.id ? (
                  <div className="border-t border-border bg-surface px-3 py-3">
                    <DeliveryDetail id={d.id} />
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        {more && items?.length ? (
          <button type="button" className="btn btn-secondary btn-sm self-center" onClick={loadMore} disabled={loadingMore}>
            {loadingMore ? <span className="spinner" aria-hidden="true" /> : null}
            Load older
          </button>
        ) : null}
      </div>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ section */

export function WebhooksSection({ ws }: { ws: Workspace }) {
  const [hooks, setHooks] = useState<Webhook[] | null>(null);
  const [eventTypes, setEventTypes] = useState<WebhookEventType[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [secret, setSecret] = useState<{ hook: Webhook; secret: string; rotated: boolean } | null>(null);
  const [editing, setEditing] = useState<Webhook | null | "new">(null);
  const [deliveriesOf, setDeliveriesOf] = useState<Webhook | null>(null);
  const [deleting, setDeleting] = useState<Webhook | null>(null);
  const [rotating, setRotating] = useState<Webhook | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [list, types] = await Promise.all([
        api<Webhook[]>(`/workspaces/${ws.id}/webhooks`),
        api<WebhookEventType[]>("/webhooks/event-types"),
      ]);
      setHooks(list);
      setEventTypes(types);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const replace = (h: Webhook) => setHooks((list) => (list ? (list.some((x) => x.id === h.id) ? list.map((x) => (x.id === h.id ? h : x)) : [h, ...list]) : [h]));

  const onSaved = (h: Webhook) => {
    const { secret: s, ...rest } = h;
    replace(rest);
    if (s) setSecret({ hook: rest, secret: s, rotated: false });
    else setNotice({ kind: "success", text: "Webhook saved." });
  };

  const setActive = async (h: Webhook, active: boolean) => {
    setBusyId(h.id);
    setNotice(null);
    try {
      replace(await api<Webhook>(`/webhooks/${h.id}`, { method: "PATCH", body: { active } }));
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    } finally {
      setBusyId(null);
    }
  };

  const ping = async (h: Webhook) => {
    setBusyId(h.id);
    setNotice(null);
    try {
      await api<WebhookDelivery>(`/webhooks/${h.id}/ping`, { method: "POST" });
      setNotice({ kind: "success", text: `Test event sent to ${hostOf(h.url)}. Open Deliveries to see the response.` });
    } catch (e) {
      setNotice({ kind: "danger", text: e instanceof ApiError && e.status === 503 ? "The delivery service is not available right now. Try again in a moment." : errorMessage(e) });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <Section
      title="Webhooks"
      description="Send signed HTTP notifications to your own services when runs, jobs, files or knowledge documents change."
    >
      <div className="flex flex-col gap-4">
        {secret ? (
          <Alert
            kind="success"
            title={secret.rotated ? "New signing secret" : "Webhook added. Copy its signing secret now"}
            action={
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSecret(null)}>
                I&apos;ve saved it
              </button>
            }
          >
            <p>
              Use this secret to verify the <span className="font-mono">Virelo-Signature</span> header. It won&apos;t be shown again.
              {secret.rotated ? " The old secret stopped working immediately." : ""}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <code className="break-all rounded-lg border border-border bg-surface-2 px-3 py-1.5 font-mono text-xs text-fg">{secret.secret}</code>
              <CopyButton text={secret.secret} label="Copy secret" className="btn btn-secondary btn-sm" />
            </div>
          </Alert>
        ) : null}
        {notice ? <Alert kind={notice.kind}>{notice.text}</Alert> : null}
        {error ? (
          <ErrorState title="Couldn't load webhooks" message={error} onRetry={load} className="py-6" />
        ) : !hooks ? (
          <div className="space-y-2" role="status" aria-label="Loading webhooks">
            {[0, 1].map((i) => (
              <div key={i} className="skeleton h-16" />
            ))}
          </div>
        ) : hooks.length === 0 ? (
          <EmptyState
            icon={<IconLink size={22} />}
            title="No webhooks"
            action={
              <button type="button" className="btn btn-primary" onClick={() => setEditing("new")}>
                <IconPlus size={16} /> Add webhook
              </button>
            }
          >
            Point a webhook at your CI, chat bot or automation tool to react when work finishes in this workspace.
          </EmptyState>
        ) : (
          <>
            <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
              {hooks.map((h) => (
                <li key={h.id} className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                      <span className="truncate">{h.name || hostOf(h.url)}</span>
                      {h.active ? <span className="badge badge-success">Active</span> : <span className="badge badge-danger">Disabled</span>}
                      {h.active && h.failure_count > 0 ? (
                        <span className="badge badge-warning" title="Deliveries that failed after every retry, in a row">
                          {h.failure_count} failed in a row
                        </span>
                      ) : null}
                    </div>
                    <div className="truncate font-mono text-xs text-muted" title={h.url}>
                      {h.url}
                    </div>
                    <div className="mt-0.5 text-xs text-muted">
                      {describeEvents(h.events)} · secret <span className="font-mono">{h.secret_hint}</span>
                      {h.last_success_at ? ` · last success ${relativeTime(h.last_success_at)}` : ""}
                      {h.last_failure_at ? ` · last failure ${relativeTime(h.last_failure_at)}` : ""}
                    </div>
                    {!h.active && h.disabled_reason ? <div className="mt-1 text-xs text-danger">{h.disabled_reason}</div> : null}
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {busyId === h.id ? <span className="spinner text-muted" aria-hidden="true" /> : null}
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => setDeliveriesOf(h)}>
                      <IconActivity size={14} /> Deliveries
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => ping(h)} disabled={!h.active || busyId !== null}>
                      <IconSend size={14} /> <span className="hidden md:inline">Send test event</span>
                      <span className="md:hidden">Test</span>
                    </button>
                    <DropdownMenu trigger={<IconDots size={16} />} label={`Actions for ${h.name || hostOf(h.url)}`} align="right">
                      {(close) => (
                        <>
                          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); setEditing(h); }}>
                            Edit
                          </button>
                          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); setActive(h, !h.active); }}>
                            {h.active ? "Disable" : "Enable"}
                          </button>
                          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); setRotating(h); }}>
                            Rotate secret
                          </button>
                          <button type="button" role="menuitem" className="menu-item menu-item-danger" onClick={() => { close(); setDeleting(h); }}>
                            Delete
                          </button>
                        </>
                      )}
                    </DropdownMenu>
                  </div>
                </li>
              ))}
            </ul>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-xs text-muted">
                Failed deliveries are retried for about a day. A webhook is disabled after 5 events in a row fail every retry.
              </p>
              <button type="button" className="btn btn-secondary btn-sm shrink-0" onClick={() => setEditing("new")} disabled={hooks.length >= 25}>
                <IconPlus size={14} /> Add webhook
              </button>
            </div>
          </>
        )}
      </div>

      <HookDialog
        open={editing !== null}
        onClose={() => setEditing(null)}
        ws={ws}
        hook={editing === "new" ? null : editing}
        eventTypes={eventTypes}
        onSaved={onSaved}
      />
      <DeliveriesDialog hook={deliveriesOf} onClose={() => setDeliveriesOf(null)} />
      <ConfirmDialog
        open={rotating !== null}
        onClose={() => setRotating(null)}
        title="Rotate the signing secret?"
        confirmLabel="Rotate secret"
        onConfirm={async () => {
          if (!rotating) return;
          const h = await api<Webhook>(`/webhooks/${rotating.id}/rotate-secret`, { method: "POST" });
          const { secret: s, ...rest } = h;
          replace(rest);
          if (s) setSecret({ hook: rest, secret: s, rotated: true });
        }}
      >
        Deliveries are signed with a new secret from now on, and the old one stops working at once. Update your receiver right after.
      </ConfirmDialog>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete webhook?"
        confirmLabel="Delete"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/webhooks/${deleting.id}`, { method: "DELETE" });
          setHooks((list) => list?.filter((x) => x.id !== deleting.id) ?? null);
          if (secret?.hook.id === deleting.id) setSecret(null);
        }}
      >
        <span className="break-all font-mono text-fg">{deleting?.url}</span> will stop receiving events, and its delivery log is deleted.
      </ConfirmDialog>
    </Section>
  );
}
