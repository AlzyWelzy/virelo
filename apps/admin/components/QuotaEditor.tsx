// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import type { QuotaKey, QuotaValues } from "@/lib/types";
import { Alert, Dialog, Field, SubmitButton } from "./ui";

export const QUOTA_FIELDS: { key: QuotaKey; label: string; hint: string; max?: number; decimal?: boolean; group: string }[] = [
  { key: "max_concurrent_runs", label: "Concurrent chat answers", hint: "Answers in progress at once. 0 blocks new answers.", max: 100, group: "Chat" },
  { key: "daily_tokens", label: "Tokens per day", hint: "Input plus output tokens over a rolling 24 hours (chat and evaluations). Blank = unlimited.", group: "Chat" },
  { key: "max_concurrent_jobs", label: "Concurrent jobs", hint: "Background jobs queued or running at once (indexing, media, evaluations).", max: 100, group: "Jobs" },
  { key: "documents_per_day", label: "Documents per day", hint: "Knowledge-base documents indexed per rolling 24 hours.", group: "Jobs" },
  { key: "images_per_day", label: "Images per day", hint: "Generated images per rolling 24 hours.", group: "Jobs" },
  { key: "video_seconds_per_day", label: "Video seconds per day", hint: "Seconds of generated video per rolling 24 hours.", group: "Jobs" },
  { key: "renders_per_day", label: "Video renders per day", hint: "Video editor renders (FFmpeg, on the CPU) per rolling 24 hours.", group: "Jobs" },
  { key: "speech_seconds_per_day", label: "Speech seconds per day", hint: "Seconds of speech synthesised or transcribed per rolling 24 hours.", group: "Jobs" },
  { key: "max_storage_gb", label: "Storage (GB)", hint: "Files and generated media this user may store.", decimal: true, group: "Storage" },
  { key: "max_workspaces", label: "Owned workspaces", hint: "Workspaces this user may own.", max: 1000, group: "Storage" },
];

export function formatQuota(key: QuotaKey, v: number | null | undefined): string {
  if (v === null || v === undefined) return key === "daily_tokens" ? "Unlimited" : "—";
  return key === "max_storage_gb" ? `${formatNumber(v)} GB` : formatNumber(v);
}

export function toStrings(values: QuotaValues): Record<string, string> {
  const out: Record<string, string> = {};
  for (const f of QUOTA_FIELDS) {
    const v = values[f.key];
    out[f.key] = v === null || v === undefined ? "" : String(v);
  }
  return out;
}

/** Parse the form strings; blank = not set. Throws a readable Error on invalid input. */
export function parseQuotas(values: Record<string, string>): QuotaValues {
  const out: QuotaValues = {};
  for (const f of QUOTA_FIELDS) {
    const t = (values[f.key] ?? "").trim().replace(/[,_\s]/g, "");
    if (!t) continue;
    const ok = f.decimal ? /^\d+(\.\d+)?$/.test(t) : /^\d+$/.test(t);
    if (!ok) throw new Error(`${f.label} must be a ${f.decimal ? "non-negative number" : "whole number"}.`);
    const n = Number(t);
    if (f.max !== undefined && n > f.max) throw new Error(`${f.label} can be at most ${f.max}.`);
    out[f.key] = n;
  }
  return out;
}

/** The quota inputs, grouped. `fallback` provides the placeholder shown for blank fields. */
export function QuotaFields({ idBase, values, onChange, fallback, fallbackLabel }: {
  idBase: string;
  values: Record<string, string>;
  onChange: (key: QuotaKey, v: string) => void;
  fallback: QuotaValues;
  fallbackLabel: string;
}) {
  const groups = Array.from(new Set(QUOTA_FIELDS.map((f) => f.group)));
  return (
    <div className="flex flex-col gap-5">
      {groups.map((g) => (
        <fieldset key={g} className="m-0 min-w-0 border-0 p-0">
          <legend className="mb-2 text-xs font-semibold uppercase tracking-wider text-subtle">{g}</legend>
          <div className="grid gap-4 sm:grid-cols-2">
            {QUOTA_FIELDS.filter((f) => f.group === g).map((f) => (
              <Field key={f.key} label={f.label} htmlFor={`${idBase}-${f.key}`} hint={f.hint}>
                <input
                  id={`${idBase}-${f.key}`}
                  className="input"
                  inputMode={f.decimal ? "decimal" : "numeric"}
                  placeholder={`${fallbackLabel} (${formatQuota(f.key, fallback[f.key])})`}
                  value={values[f.key] ?? ""}
                  onChange={(e) => onChange(f.key, e.target.value)}
                />
              </Field>
            ))}
          </div>
        </fieldset>
      ))}
    </div>
  );
}

/** Edit one user's own quota overrides. Blank fields use the installation defaults. */
export function UserQuotaDialog({ user, defaults, onClose, onSaved }: {
  user: { id: string; email: string; name: string; quotas: QuotaValues } | null;
  defaults: QuotaValues;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!user) return;
    setValues(toStrings(user.quotas ?? {}));
    setError(null);
    setBusy(false);
  }, [user]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!user) return;
    setError(null);
    let body: QuotaValues;
    try {
      body = parseQuotas(values);
    } catch (err) {
      setError(errorMessage(err));
      return;
    }
    setBusy(true);
    try {
      await api(`/api/admin/users/${user.id}/quotas`, { method: "PUT", body });
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={user !== null}
      onClose={busy ? () => {} : onClose}
      wide
      title="Resource quotas"
      description={
        user ? (
          <>
            Limits for {user.name ? `${user.name} (${user.email})` : user.email}. Leave a field blank to use the installation
            default. Quotas share this server fairly; they are not billing.
          </>
        ) : null
      }
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1" noValidate>
        <QuotaFields idBase="uq" values={values} onChange={(k, v) => setValues((s) => ({ ...s, [k]: v }))} fallback={defaults} fallbackLabel="Default" />
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="-mx-5 mt-1 flex justify-end gap-2 border-t border-border bg-surface-2 px-5 py-3.5">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy}>Save quotas</SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}
