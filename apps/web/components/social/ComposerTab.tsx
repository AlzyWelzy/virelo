// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { useJobStream } from "@/lib/jobs";
import {
  ASPECTS,
  EDITABLE,
  fromLocalInput,
  toLocalInput,
  type Aspect,
  type AssistSuggestion,
  type LinkPreview,
  type MediaRef,
  type PlatformKey,
  type SocialAccount,
  type SocialPost,
  type TargetCheck,
} from "@/lib/social";
import type { Asset, Job } from "@/lib/types";
import { IconImage, IconLink, IconSparkle, IconVideo, IconX } from "../icons";
import { Alert, Dialog, EmptyState, ErrorState, Field, LoadingState, ProgressBar, Section } from "../ui";
import { AccountLabel, CharCount, PlatformMark, StatusBadge, Toggle } from "./shared";
import type { SocialCtx } from "./SocialPage";

type Attached = MediaRef & { asset?: Asset };
type TargetDraft = { text: string; custom: boolean };

function splitTags(s: string): string[] {
  return s
    .split(/[\s,]+/)
    .map((t) => t.replace(/^#/, "").trim())
    .filter(Boolean);
}

/* ------------------------------------------------------------------ media picker */

function MediaPicker({ ctx, open, onClose, onPick, exclude }: {
  ctx: SocialCtx;
  open: boolean;
  onClose: () => void;
  onPick: (a: Asset) => void;
  exclude: string[];
}) {
  const [kind, setKind] = useState<"image" | "video">("image");
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setAssets(null);
    setError(null);
    api<Asset[]>(`/workspaces/${ctx.ws.id}/assets?kind=${kind}&limit=60`)
      .then(setAssets)
      .catch((e) => setError(errorMessage(e)));
  }, [open, kind, ctx.ws.id]);

  return (
    <Dialog open={open} onClose={onClose} wide title="Attach from Files" description="Upload new images and videos in Files; rendered videos from video projects are there too.">
      <div className="flex flex-col gap-3 pb-1">
        <div className="flex gap-2" role="group" aria-label="File type">
          {(["image", "video"] as const).map((k) => (
            <button key={k} type="button" className={`btn btn-sm ${kind === k ? "btn-primary" : "btn-secondary"}`} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {k === "image" ? <IconImage size={14} /> : <IconVideo size={14} />} {k === "image" ? "Images" : "Videos"}
            </button>
          ))}
        </div>
        {error ? (
          <ErrorState message={error} />
        ) : assets === null ? (
          <LoadingState label="Loading files…" />
        ) : assets.length === 0 ? (
          <EmptyState title={`No ${kind}s in Files yet`}>Upload them in Files, then attach them here.</EmptyState>
        ) : (
          <ul className="grid max-h-[55vh] grid-cols-2 gap-2 overflow-y-auto sm:grid-cols-4">
            {assets.map((a) => {
              const taken = exclude.includes(a.id);
              return (
                <li key={a.id}>
                  <button
                    type="button"
                    disabled={taken}
                    onClick={() => {
                      onPick(a);
                      onClose();
                    }}
                    className="flex w-full flex-col gap-1 rounded-xl border border-border bg-surface p-1.5 text-left text-xs hover:bg-surface-2 disabled:opacity-50"
                  >
                    <MediaThumb asset={a} />
                    <span className="truncate px-0.5">{a.name}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Dialog>
  );
}

function MediaThumb({ asset }: { asset?: Asset }) {
  if (!asset) return <div className="skeleton aspect-square w-full rounded-lg" />;
  if (asset.kind === "image")
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={asset.url} alt="" className="aspect-square w-full rounded-lg bg-surface-2 object-cover" loading="lazy" />;
  return (
    <div className="flex aspect-square w-full items-center justify-center rounded-lg bg-surface-2 text-muted">
      <IconVideo size={28} />
    </div>
  );
}

/* ------------------------------------------------------------------ prepare media */

function PrepareDialog({ ctx, item, platforms, onClose, onDone }: {
  ctx: SocialCtx;
  item: Attached | null;
  platforms: PlatformKey[];
  onClose: () => void;
  onDone: (asset: Asset) => void;
}) {
  const [platform, setPlatform] = useState<PlatformKey>("mastodon");
  const [aspect, setAspect] = useState<Aspect | "">("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!item) return;
    setPlatform(platforms[0] ?? "mastodon");
    setAspect("");
    setJobId(null);
    setError(null);
    setBusy(false);
  }, [item, platforms]);

  const finished = useCallback(
    async (j: Job | null) => {
      setBusy(false);
      if (!j || j.status !== "succeeded") {
        setError(j?.error || "The file could not be prepared.");
        return;
      }
      const id = String((j.output as { asset_id?: string } | null)?.asset_id ?? "");
      try {
        onDone(await api<Asset>(`/assets/${id}`));
        onClose();
      } catch (e) {
        setError(errorMessage(e));
      }
    },
    [onClose, onDone],
  );
  const job = useJobStream(jobId, finished);

  const start = async () => {
    if (!item) return;
    setBusy(true);
    setError(null);
    try {
      const j = await api<Job>(`/workspaces/${ctx.ws.id}/social/media/prepare`, {
        body: { asset_id: item.asset_id, platform, aspect: aspect || null },
      });
      setJobId(j.id);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={item !== null}
      onClose={() => !busy && onClose()}
      title="Adapt for a platform"
      description="Creates a converted copy in Files (format, size and aspect ratio) and attaches it instead. The original is kept."
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="button" className="btn btn-primary" onClick={start} disabled={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : null} Adapt
          </button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Platform" htmlFor="sp-platform">
            <select id="sp-platform" className="select" value={platform} onChange={(e) => setPlatform(e.target.value as PlatformKey)} disabled={busy}>
              {ctx.platforms.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Aspect ratio" htmlFor="sp-aspect">
            <select id="sp-aspect" className="select" value={aspect} onChange={(e) => setAspect(e.target.value as Aspect | "")} disabled={busy}>
              <option value="">Keep (only fix size and format)</option>
              {ASPECTS.map((a) => (
                <option key={a} value={a}>
                  {a}
                </option>
              ))}
            </select>
          </Field>
        </div>
        {busy ? <ProgressBar value={job?.progress ?? null} label="Preparing the file" /> : null}
        {busy && job?.output?.note ? <p className="hint">{job.output.note}</p> : null}
      </div>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ AI assist */

function AssistPanel({ ctx, body, link, platforms, onUse }: {
  ctx: SocialCtx;
  body: string;
  link: string;
  platforms: PlatformKey[];
  onUse: (s: { text?: string; variant?: [PlatformKey, string]; hashtags?: string[] }) => void;
}) {
  const [brief, setBrief] = useState("");
  const [tone, setTone] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [suggestion, setSuggestion] = useState<AssistSuggestion | null>(null);

  const finished = useCallback((j: Job | null) => {
    setBusy(false);
    if (!j || j.status !== "succeeded") {
      setError(j?.error || "The model could not write a suggestion. Is the language model running?");
      return;
    }
    setSuggestion(((j.output ?? {}) as { suggestion?: AssistSuggestion }).suggestion ?? null);
  }, []);
  const job = useJobStream(jobId, finished);

  const run = async (mode: "draft" | "rewrite") => {
    setBusy(true);
    setError(null);
    setSuggestion(null);
    try {
      const j = await api<Job>(`/workspaces/${ctx.ws.id}/social/assist`, {
        body: { mode, brief, text: mode === "rewrite" ? body : "", platforms, tone, link_url: link },
      });
      setJobId(j.id);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <Section title="AI assist" description={`Uses the workspace's own model${ctx.settings.brand_voice ? " and brand voice" : ""}. Nothing is saved until you use it.`}>
      <div className="flex flex-col gap-3">
        <Field label="What should the post say?" htmlFor="as-brief">
          <textarea id="as-brief" className="textarea min-h-20" value={brief} maxLength={4000} onChange={(e) => setBrief(e.target.value)} placeholder="e.g. Announce the 2.0 release: faster search, offline mode. Invite people to the webinar on Thursday." />
        </Field>
        <Field label="Tone (optional)" htmlFor="as-tone">
          <input id="as-tone" className="input" value={tone} maxLength={200} onChange={(e) => setTone(e.target.value)} placeholder="e.g. warm, confident" />
        </Field>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn btn-secondary" disabled={busy || !brief.trim()} onClick={() => run("draft")}>
            <IconSparkle size={16} /> Draft
          </button>
          <button type="button" className="btn btn-secondary" disabled={busy || !body.trim()} onClick={() => run("rewrite")}>
            <IconSparkle size={16} /> Rewrite my text
          </button>
        </div>
        {busy ? <ProgressBar value={job?.progress ?? null} label="Writing" /> : null}
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {suggestion ? (
          <div className="flex flex-col gap-3 rounded-xl border border-border bg-surface-2 p-3">
            <div>
              <p className="whitespace-pre-wrap text-sm">{suggestion.text}</p>
              <button type="button" className="btn btn-primary btn-sm mt-2" onClick={() => onUse({ text: suggestion.text })}>
                Use as the text
              </button>
            </div>
            {Object.entries(suggestion.variants).map(([k, v]) =>
              v ? (
                <div key={k} className="border-t border-border pt-3">
                  <div className="mb-1 flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-2 text-xs font-semibold">
                      <PlatformMark platform={k as PlatformKey} size={18} /> {ctx.platforms.find((p) => p.key === k)?.label}
                    </span>
                    <CharCount used={v.characters} limit={v.limit} />
                  </div>
                  <p className="whitespace-pre-wrap text-sm">{v.text}</p>
                  <button type="button" className="btn btn-ghost btn-sm mt-1" onClick={() => onUse({ variant: [k as PlatformKey, v.text] })}>
                    Use for {ctx.platforms.find((p) => p.key === k)?.label} accounts
                  </button>
                </div>
              ) : null,
            )}
            {suggestion.hashtags.length ? (
              <div className="border-t border-border pt-3 text-sm">
                {suggestion.hashtags.map((h) => `#${h}`).join(" ")}
                <button type="button" className="btn btn-ghost btn-sm ml-2" onClick={() => onUse({ hashtags: suggestion.hashtags })}>
                  Add hashtags
                </button>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ composer */

export function ComposerTab({ ctx, postId, at }: { ctx: SocialCtx; postId: string | null; at: string | null }) {
  const [loaded, setLoaded] = useState<SocialPost | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [body, setBody] = useState("");
  const [tags, setTags] = useState("");
  const [link, setLink] = useState("");
  const [media, setMedia] = useState<Attached[]>([]);
  const [targets, setTargets] = useState<Record<string, TargetDraft>>({});
  const [when, setWhen] = useState<"now" | "later">(at ? "later" : "now");
  const [scheduledAt, setScheduledAt] = useState(toLocalInput(at));
  const [dryRun, setDryRun] = useState(ctx.settings.default_dry_run);
  const [checks, setChecks] = useState<TargetCheck[]>([]);
  const [preview, setPreview] = useState<LinkPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [preparing, setPreparing] = useState<Attached | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<SocialPost | null>(null);

  const active = ctx.accounts.filter((a) => a.status === "active");
  const byId = useMemo(() => Object.fromEntries(ctx.accounts.map((a) => [a.id, a])), [ctx.accounts]);
  const readOnly = !ctx.writable || (loaded !== null && !EDITABLE.includes(loaded.status));

  // Load an existing post.
  useEffect(() => {
    if (!postId) return;
    let stop = false;
    api<SocialPost>(`/social/posts/${postId}`)
      .then(async (p) => {
        if (stop) return;
        setLoaded(p);
        setBody(p.body);
        setTags(p.hashtags.map((h) => `#${h}`).join(" "));
        setLink(p.link_url ?? "");
        setDryRun(p.dry_run);
        setTargets(Object.fromEntries(p.targets.map((t) => [t.account_id, { text: t.text, custom: Boolean(t.text) }])));
        if (p.scheduled_at) {
          setWhen("later");
          setScheduledAt(toLocalInput(p.scheduled_at));
        }
        const withAssets = await Promise.all(
          p.media.map(async (m) => ({ ...m, asset: await api<Asset>(`/assets/${m.asset_id}`).catch(() => undefined) })),
        );
        if (!stop) setMedia(withAssets);
      })
      .catch((e) => !stop && setLoadError(errorMessage(e)));
    return () => {
      stop = true;
    };
  }, [postId]);

  const payload = useMemo(
    () => ({
      body,
      hashtags: splitTags(tags),
      link_url: link.trim(),
      media: media.map((m) => ({ asset_id: m.asset_id, alt: m.alt })),
      targets: Object.entries(targets).map(([account_id, t]) => ({ account_id, text: t.custom ? t.text : "" })),
    }),
    [body, tags, link, media, targets],
  );

  // Live per-account preview: final text, characters against the limit, and problems.
  const seq = useRef(0);
  useEffect(() => {
    if (payload.targets.length === 0) {
      setChecks([]);
      return;
    }
    const id = ++seq.current;
    const t = setTimeout(() => {
      api<TargetCheck[]>(`/workspaces/${ctx.ws.id}/social/preview`, { body: payload })
        .then((c) => id === seq.current && setChecks(c))
        .catch((e) => id === seq.current && setChecks([{ account_id: null, problems: [errorMessage(e)] }]));
    }, 350);
    return () => clearTimeout(t);
  }, [payload, ctx.ws.id]);

  const toggleTarget = (a: SocialAccount) =>
    setTargets((cur) => {
      const next = { ...cur };
      if (next[a.id]) delete next[a.id];
      else next[a.id] = { text: "", custom: false };
      return next;
    });

  const fetchPreview = async () => {
    setPreviewError(null);
    setPreview(null);
    try {
      setPreview(await api<LinkPreview>(`/workspaces/${ctx.ws.id}/social/link-preview`, { body: { url: link.trim() } }));
    } catch (e) {
      setPreviewError(errorMessage(e));
    }
  };

  const save = async (): Promise<SocialPost> => {
    const scheduled = when === "later" ? fromLocalInput(scheduledAt) : null;
    const b = { ...payload, dry_run: dryRun, ...(scheduled ? { scheduled_at: scheduled } : {}) };
    const p = loaded
      ? await api<SocialPost>(`/social/posts/${loaded.id}`, { method: "PATCH", body: b })
      : await api<SocialPost>(`/workspaces/${ctx.ws.id}/social/posts`, { body: b });
    setLoaded(p);
    return p;
  };

  const act = async (what: "draft" | "schedule") => {
    setBusy(what);
    setError(null);
    try {
      let p = await save();
      if (what === "schedule") {
        const scheduled = when === "later" ? fromLocalInput(scheduledAt) : null;
        if (when === "later" && !scheduled) throw new Error("Choose a date and time.");
        p = await api<SocialPost>(`/social/posts/${p.id}/schedule`, { body: { scheduled_at: scheduled, dry_run: dryRun } });
      }
      setDone(p);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const useAssist = (s: { text?: string; variant?: [PlatformKey, string]; hashtags?: string[] }) => {
    if (s.text !== undefined) setBody(s.text);
    if (s.hashtags) setTags((cur) => [...new Set([...splitTags(cur), ...s.hashtags!])].map((h) => `#${h}`).join(" "));
    if (s.variant) {
      const [platform, text] = s.variant;
      setTargets((cur) => {
        const next = { ...cur };
        for (const a of active.filter((x) => x.platform === platform)) next[a.id] = { text, custom: true };
        return next;
      });
    }
  };

  if (postId && loadError) return <ErrorState message={loadError} />;
  if (postId && !loaded) return <LoadingState label="Loading the post…" />;

  if (done) {
    const status = done.status;
    return (
      <Section title={status === "draft" ? "Draft saved" : status === "pending_approval" ? "Sent for approval" : "Scheduled"}>
        <div className="flex flex-col gap-3">
          <p className="text-sm text-muted">
            {status === "draft"
              ? "The post is saved as a draft."
              : status === "pending_approval"
                ? "An owner or admin has been asked to approve it. You'll be notified when they do."
                : done.dry_run
                  ? "This is a dry run: it goes through every step and records what would be sent, without publishing."
                  : "It will be published at its time. You can follow it in the queue."}
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn btn-primary" onClick={() => ctx.edit(null)}>
              Write another post
            </button>
            <button type="button" className="btn btn-secondary" onClick={() => ctx.go("queue")}>
              Open the queue
            </button>
          </div>
        </div>
      </Section>
    );
  }

  const platformsChosen = [...new Set(Object.keys(targets).map((id) => byId[id]?.platform).filter(Boolean))] as PlatformKey[];
  const blocking = checks.some((c) => c.problems.length > 0);

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_22rem]">
      <div className="flex min-w-0 flex-col gap-5">
        {loaded ? (
          <Alert kind={readOnly ? "warning" : "info"} title={<span className="inline-flex items-center gap-2">Editing a post <StatusBadge status={loaded.status} /></span>}>
            {readOnly
              ? ctx.writable
                ? "Published, publishing and failed posts can't be edited. Duplicate it from the queue to reuse it."
                : "You can read this post; only members, admins and owners can change it."
              : loaded.status === "scheduled" && ctx.settings.require_approval && !ctx.manager
                ? "Changing a scheduled post sends it back for approval."
                : loaded.review_comment
                  ? `Reviewer's note: ${loaded.review_comment}`
                  : "Changes are saved to this post."}
            {loaded.error ? <span className="mt-1 block text-danger">{loaded.error}</span> : null}
          </Alert>
        ) : null}
        {!ctx.writable && !loaded ? <Alert kind="info">Viewers can read posts but not write them.</Alert> : null}

        <Section title="Post">
          <fieldset disabled={readOnly} className="flex flex-col gap-4">
            <Field label="Text" htmlFor="sc-body" hint="Written once; each account below shows how it will look there.">
              <textarea id="sc-body" className="textarea min-h-40" value={body} maxLength={20000} onChange={(e) => setBody(e.target.value)} placeholder="What do you want to share?" />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Hashtags" htmlFor="sc-tags" hint="Separated by spaces or commas; added at the end where missing.">
                <input id="sc-tags" className="input" value={tags} onChange={(e) => setTags(e.target.value)} placeholder="#launch #opensource" />
              </Field>
              <Field label="Link" htmlFor="sc-link" hint="Added to the text where it isn't already; shown as a card where supported.">
                <div className="flex gap-2">
                  <input id="sc-link" className="input" type="url" value={link} maxLength={2000} onChange={(e) => { setLink(e.target.value); setPreview(null); setPreviewError(null); }} placeholder="https://" />
                  <button type="button" className="btn btn-secondary shrink-0" disabled={!/^https?:\/\/.+/.test(link.trim())} onClick={fetchPreview} aria-label="Preview the link">
                    <IconLink size={16} />
                  </button>
                </div>
              </Field>
            </div>
            {previewError ? <p className="hint">Link preview unavailable: {previewError}</p> : null}
            {preview ? (
              <div className="flex gap-3 rounded-xl border border-border p-3">
                {preview.image_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={preview.image_url} alt="" className="h-16 w-24 shrink-0 rounded-md object-cover" referrerPolicy="no-referrer" />
                ) : null}
                <div className="min-w-0 text-sm">
                  <div className="truncate text-xs text-muted">{preview.site_name}</div>
                  <div className="font-semibold">{preview.title || preview.url}</div>
                  <div className="line-clamp-2 text-muted">{preview.description}</div>
                </div>
              </div>
            ) : null}

            <div>
              <div className="label">Media</div>
              {media.length ? (
                <ul className="grid gap-3 sm:grid-cols-2">
                  {media.map((m, i) => (
                    <li key={m.asset_id} className="flex gap-3 rounded-xl border border-border p-2">
                      <div className="w-20 shrink-0">
                        <MediaThumb asset={m.asset} />
                      </div>
                      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                        <div className="flex items-start justify-between gap-1">
                          <span className="truncate text-xs font-medium">{m.asset?.name ?? "File"}</span>
                          <button type="button" className="icon-btn h-6 w-6" aria-label={`Remove ${m.asset?.name ?? "file"}`} onClick={() => setMedia(media.filter((_, j) => j !== i))}>
                            <IconX size={14} />
                          </button>
                        </div>
                        <label className="sr-only" htmlFor={`sc-alt-${i}`}>
                          Description for people who can&apos;t see it
                        </label>
                        <input id={`sc-alt-${i}`} className="input py-1 text-xs" value={m.alt} maxLength={1500} placeholder="Describe it (alt text)" onChange={(e) => setMedia(media.map((x, j) => (j === i ? { ...x, alt: e.target.value } : x)))} />
                        <button type="button" className="btn btn-ghost btn-sm self-start" onClick={() => setPreparing(m)}>
                          Adapt for a platform…
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              ) : null}
              <button type="button" className="btn btn-secondary btn-sm mt-2" onClick={() => setPickerOpen(true)} disabled={readOnly || media.length >= 10}>
                <IconImage size={14} /> Attach from Files
              </button>
            </div>
          </fieldset>
        </Section>

        <Section title="Accounts" description="Choose where to publish. Each account shows exactly what will be sent.">
          <fieldset disabled={readOnly} className="flex flex-col gap-3">
            <legend className="sr-only">Accounts to publish to</legend>
            {ctx.accounts.map((a) => {
              const chosen = Boolean(targets[a.id]);
              const check = checks.find((c) => c.account_id === a.id);
              const t = targets[a.id];
              return (
                <div key={a.id} className={`rounded-xl border p-3 ${chosen ? "border-accent" : "border-border"}`}>
                  <label className="flex cursor-pointer items-center gap-3">
                    <input type="checkbox" checked={chosen} disabled={a.status !== "active" && !chosen} onChange={() => toggleTarget(a)} />
                    <AccountLabel account={a} />
                    {a.status !== "active" ? <span className="badge badge-danger ml-auto">{a.status === "needs_reauth" ? "Reconnect" : "Disabled"}</span> : null}
                    {chosen && check?.limit ? (
                      <span className="ml-auto">
                        <CharCount used={check.characters ?? 0} limit={check.limit} />
                      </span>
                    ) : null}
                  </label>
                  {chosen ? (
                    <div className="mt-3 flex flex-col gap-2 pl-7">
                      {t?.custom ? (
                        <textarea
                          aria-label={`Text for ${a.handle}`}
                          className="textarea min-h-24 text-sm"
                          value={t.text}
                          maxLength={20000}
                          onChange={(e) => setTargets({ ...targets, [a.id]: { text: e.target.value, custom: true } })}
                        />
                      ) : (
                        <p className="whitespace-pre-wrap rounded-lg bg-surface-2 p-2.5 text-sm">{check?.text ?? (body || " ")}</p>
                      )}
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm self-start"
                        onClick={() => setTargets({ ...targets, [a.id]: t?.custom ? { text: "", custom: false } : { text: body, custom: true } })}
                      >
                        {t?.custom ? "Use the main text" : "Write a different text for this account"}
                      </button>
                      {check?.problems.length ? (
                        <ul className="list-disc pl-5 text-sm text-danger">
                          {check.problems.map((p) => (
                            <li key={p}>{p}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              );
            })}
            {checks.find((c) => c.account_id === null) ? <Alert kind="danger">{checks.find((c) => c.account_id === null)?.problems.join(" ")}</Alert> : null}
          </fieldset>
        </Section>
      </div>

      <div className="flex min-w-0 flex-col gap-5">
        <Section title="Publish">
          <fieldset disabled={readOnly || busy !== null} className="flex flex-col gap-4">
            <div role="radiogroup" aria-label="When" className="flex flex-col gap-2 text-sm">
              <label className="flex items-center gap-2">
                <input type="radio" name="sc-when" checked={when === "now"} onChange={() => setWhen("now")} /> As soon as possible
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="sc-when" checked={when === "later"} onChange={() => setWhen("later")} /> At a time
              </label>
              {when === "later" ? (
                <input aria-label="Date and time (your time zone)" type="datetime-local" className="input" value={scheduledAt} onChange={(e) => setScheduledAt(e.target.value)} />
              ) : null}
            </div>
            <Toggle id="sc-dry" checked={dryRun} onChange={setDryRun} label="Dry run" hint="Go through every step without publishing; see exactly what would be sent." />
            {ctx.settings.require_approval && !ctx.manager ? <p className="hint">An owner or admin approves posts before they are published.</p> : null}
            {ctx.settings.paused ? <p className="hint text-warning">Publishing is paused: scheduled posts wait until it is resumed.</p> : null}
            {error ? <Alert kind="danger">{error}</Alert> : null}
            <div className="flex flex-col gap-2">
              <button
                type="button"
                className="btn btn-primary"
                disabled={Object.keys(targets).length === 0 || blocking}
                onClick={() => act("schedule")}
              >
                {busy === "schedule" ? <span className="spinner" aria-hidden="true" /> : null}
                {ctx.settings.require_approval && !ctx.manager ? "Send for approval" : when === "now" ? (dryRun ? "Dry run now" : "Publish now") : "Schedule"}
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => act("draft")}>
                {busy === "draft" ? <span className="spinner" aria-hidden="true" /> : null}
                {loaded ? "Save changes" : "Save draft"}
              </button>
              {blocking ? <p className="hint">Fix the problems shown under the accounts first.</p> : null}
            </div>
          </fieldset>
        </Section>
        {ctx.writable && !readOnly ? <AssistPanel ctx={ctx} body={body} link={link} platforms={platformsChosen} onUse={useAssist} /> : null}
        {active.length === 0 ? (
          <Alert kind="warning">
            No account can publish right now.{" "}
            <button type="button" className="underline" onClick={() => ctx.go("accounts")}>
              Check the accounts
            </button>
            .
          </Alert>
        ) : null}
        {loaded && ctx.writable ? (
          <button type="button" className="btn btn-ghost btn-sm self-start" onClick={() => ctx.edit(null)}>
            Start a new post instead
          </button>
        ) : null}
      </div>

      <MediaPicker
        ctx={ctx}
        open={pickerOpen}
        onClose={() => setPickerOpen(false)}
        exclude={media.map((m) => m.asset_id)}
        onPick={(a) => setMedia((cur) => [...cur, { asset_id: a.id, alt: "", asset: a }])}
      />
      <PrepareDialog
        ctx={ctx}
        item={preparing}
        platforms={platformsChosen}
        onClose={() => setPreparing(null)}
        onDone={(a) => setMedia((cur) => cur.map((m) => (m.asset_id === preparing?.asset_id ? { asset_id: a.id, alt: m.alt, asset: a } : m)))}
      />
    </div>
  );
}
