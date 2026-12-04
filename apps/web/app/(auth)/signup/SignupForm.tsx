// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { AuthCard } from "@/components/AuthCard";
import { IconMail } from "@/components/icons";
import { MIN_PASSWORD, PasswordHint, PasswordInput } from "@/components/PasswordInput";
import { Alert, Field, SubmitButton } from "@/components/ui";
import { api, ApiError, errorMessage, safeNext } from "@/lib/api";

export function SignupForm() {
  const params = useSearchParams();
  const next = params.get("next");
  const loginHref = next ? `/login?next=${encodeURIComponent(safeNext(next))}` : "/login";
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inviteOnly, setInviteOnly] = useState(false);
  const [done, setDone] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (password.length < MIN_PASSWORD) {
      setError(`Password must be at least ${MIN_PASSWORD} characters.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api("/auth/signup", {
        body: { email: email.trim(), password, name: name.trim(), note: note.trim() },
        redirectOn401: false,
      });
      setDone(true);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403 && /invitation/i.test(err.message)) setInviteOnly(true);
      else setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (done) {
    return (
      <AuthCard title="Check your email" footer={<Link href={loginHref}>Back to sign in</Link>}>
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-teal-soft text-teal-soft-fg">
            <IconMail size={26} />
          </div>
          <p className="text-sm text-muted">
            We sent a confirmation link to <span className="font-semibold text-fg">{email.trim()}</span>. Open it to confirm your
            email address. The link is valid for 48 hours.
          </p>
          <Alert kind="info" className="mt-5 text-left" title="What happens next">
            On this Virelo, new accounts are usually reviewed by an administrator. After you confirm your email you&apos;ll get
            another message once your account is approved.
          </Alert>
          <p className="mt-5 text-xs text-subtle">Didn&apos;t get it? Check your spam folder, or ask your administrator.</p>
        </div>
      </AuthCard>
    );
  }

  if (inviteOnly) {
    return (
      <AuthCard title="Invitation only" footer={<Link href={loginHref}>Back to sign in</Link>}>
        <Alert kind="info">
          Registration on this Virelo is by invitation only. Ask an administrator to invite you; you&apos;ll receive an email
          with a link to set your password.
        </Alert>
      </AuthCard>
    );
  }

  return (
    <AuthCard
      title="Create an account"
      description="Accounts are reviewed by an administrator before they can be used."
      footer={
        <>
          Already have an account?{" "}
          <Link href={loginHref} className="font-semibold">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="name">
          <input id="name" className="input" autoComplete="name" maxLength={200} value={name} onChange={(e) => setName(e.target.value)} autoFocus />
        </Field>
        <Field label="Email" htmlFor="email">
          <input id="email" className="input" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <div>
          <label className="label" htmlFor="password">
            Password
          </label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            required
            minLength={MIN_PASSWORD}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            aria-describedby="password-hint"
          />
          <div id="password-hint">
            <PasswordHint value={password} />
          </div>
        </div>
        <Field label={<>Note for the administrator <span className="font-normal text-muted">(optional)</span></>} htmlFor="note" hint="Who you are and why you'd like access. Helps the administrator approve you sooner.">
          <textarea id="note" className="textarea" rows={3} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
        <SubmitButton busy={busy} className="btn btn-primary btn-lg btn-block" busyLabel="Creating account…">
          Create account
        </SubmitButton>
      </form>
    </AuthCard>
  );
}
