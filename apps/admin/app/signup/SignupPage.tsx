// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { IconCheck } from "@/components/icons";
import { Alert, ErrorState, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import type { SignupMode } from "@/lib/types";

const MODES: { value: SignupMode; title: string; tag?: string; summary: string; steps: ReactNode[] }[] = [
  {
    value: "approval",
    title: "Approval required",
    tag: "Recommended",
    summary: "Anyone can request an account; an administrator decides who gets in.",
    steps: [
      "People sign up and confirm their email address.",
      "Administrators are emailed and the request appears under Users → Pending approval.",
      "The person can sign in once approved, and is emailed when that happens.",
    ],
  },
  {
    value: "open",
    title: "Open",
    summary: "Anyone who can confirm an email address gets access immediately.",
    steps: [
      "People sign up and confirm their email address.",
      "They can sign in right away — no administrator review.",
      "Use per-user quotas to limit how much each account can consume.",
    ],
  },
  {
    value: "invite",
    title: "Invitation only",
    summary: "Public sign-up is turned off; only administrators create accounts.",
    steps: [
      "The sign-up form refuses new registrations.",
      "Administrators invite people from Users → Invite user.",
      "Each invitee gets a one-time link to choose a password.",
    ],
  },
];

export function SignupPage() {
  const { data, error, reload } = useApi<{ mode: SignupMode }>("/api/admin/settings/signup");
  const [mode, setMode] = useState<SignupMode>("approval");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (data) setMode(data.mode);
  }, [data]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setResult(null);
    try {
      await api("/api/admin/settings/signup", { method: "PUT", body: { mode } });
      setResult({ ok: true, text: `Sign-up mode is now “${MODES.find((m) => m.value === mode)?.title}”.` });
      await reload(true);
    } catch (err) {
      setResult({ ok: false, text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Sign-up" description="Choose who can create an account on this installation." />
      <Section
        title="Registration mode"
        description={
          data ? (
            <>
              Currently: <strong className="text-fg">{MODES.find((m) => m.value === data.mode)?.title ?? data.mode}</strong>. Existing accounts are not affected by
              changes.
            </>
          ) : undefined
        }
      >
        {error && !data ? (
          <ErrorState title="Couldn't load sign-up settings" message={error} onRetry={() => void reload()} className="py-6" />
        ) : !data ? (
          <LoadingState />
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-5">
            <fieldset>
              <legend className="sr-only">Registration mode</legend>
              <div className="grid gap-3 lg:grid-cols-3">
                {MODES.map((m) => {
                  const selected = mode === m.value;
                  return (
                    <label
                      key={m.value}
                      className="relative flex cursor-pointer flex-col rounded-xl border p-4 transition-colors has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2"
                      style={{
                        borderColor: selected ? "var(--accent)" : "var(--border)",
                        background: selected ? "var(--accent-soft)" : "var(--surface)",
                        boxShadow: selected ? "0 0 0 1px var(--accent)" : undefined,
                        outlineColor: "var(--ring)",
                      }}
                    >
                      <input type="radio" name="mode" value={m.value} checked={selected} onChange={() => setMode(m.value)} className="sr-only" />
                      <span className="flex items-center justify-between gap-2">
                        <span className="flex items-center gap-2 font-semibold">
                          {m.title}
                          {m.tag ? <span className="badge badge-teal">{m.tag}</span> : null}
                        </span>
                        <span
                          className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2"
                          style={{ borderColor: selected ? "var(--accent)" : "var(--border-strong)", background: selected ? "var(--accent)" : "transparent", color: "var(--accent-contrast)" }}
                          aria-hidden="true"
                        >
                          {selected ? <IconCheck size={12} /> : null}
                        </span>
                      </span>
                      <span className="mt-1.5 text-sm text-muted">{m.summary}</span>
                      <ol className="mt-3 flex list-decimal flex-col gap-1 pl-4 text-sm">
                        {m.steps.map((s, i) => (
                          <li key={i}>{s}</li>
                        ))}
                      </ol>
                      {data.mode === m.value ? <span className="mt-3 text-xs font-semibold uppercase tracking-wide text-accent">Current mode</span> : null}
                    </label>
                  );
                })}
              </div>
            </fieldset>
            {mode === "open" && data.mode !== "open" ? (
              <Alert kind="warning">Open registration lets anyone with an email address use this installation&apos;s compute. Consider setting quotas.</Alert>
            ) : null}
            {mode === "invite" ? (
              <Alert kind="info">
                Invite people from <Link href="/users">Users</Link>. People who already requested an account can still be approved there.
              </Alert>
            ) : null}
            {result ? <Alert kind={result.ok ? "success" : "danger"}>{result.text}</Alert> : null}
            <div>
              <SubmitButton busy={busy} disabled={mode === data.mode}>
                Save mode
              </SubmitButton>
            </div>
          </form>
        )}
      </Section>
    </div>
  );
}
