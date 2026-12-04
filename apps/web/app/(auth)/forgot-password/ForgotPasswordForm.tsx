// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { AuthCard } from "@/components/AuthCard";
import { IconMail } from "@/components/icons";
import { Alert, Field, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";

export function ForgotPasswordForm() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/auth/password/forgot", { body: { email: email.trim() }, redirectOn401: false });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (sent) {
    return (
      <AuthCard title="Check your email" footer={<Link href="/login">Back to sign in</Link>}>
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-teal-soft text-teal-soft-fg">
            <IconMail size={26} />
          </div>
          <p className="text-sm text-muted">
            If an account exists for <span className="font-semibold text-fg">{email.trim()}</span>, we sent a link to choose a
            new password. The link is valid for 1 hour.
          </p>
          <button type="button" className="btn btn-ghost btn-sm mt-5" onClick={() => setSent(false)}>
            Use a different email
          </button>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard
      title="Reset your password"
      description="Enter the email address of your account and we'll send you a link to choose a new password."
      footer={
        <>
          Remembered it?{" "}
          <Link href="/login" className="font-semibold">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Email" htmlFor="email">
          <input id="email" className="input" type="email" autoComplete="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <SubmitButton busy={busy} className="btn btn-primary btn-lg btn-block" busyLabel="Sending…">
          Send reset link
        </SubmitButton>
      </form>
    </AuthCard>
  );
}
