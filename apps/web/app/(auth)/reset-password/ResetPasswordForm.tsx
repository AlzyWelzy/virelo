// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { AuthCard } from "@/components/AuthCard";
import { IconAlert, IconCheckCircle } from "@/components/icons";
import { MIN_PASSWORD, PasswordHint, PasswordInput } from "@/components/PasswordInput";
import { Alert, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";

export function ResetPasswordForm() {
  const token = useSearchParams().get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [keysRevoked, setKeysRevoked] = useState(0);

  if (!token) {
    return (
      <AuthCard title="Choose a password" footer={<Link href="/forgot-password">Request a new link</Link>}>
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-danger-soft text-danger">
            <IconAlert size={26} />
          </div>
          <p className="text-sm text-muted">This link is incomplete. Open the link from your email again, or request a new one.</p>
        </div>
      </AuthCard>
    );
  }

  if (done) {
    return (
      <AuthCard title="Password saved">
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-success-soft text-success">
            <IconCheckCircle size={26} />
          </div>
          <p className="text-sm text-muted">
            Your password is set. For your security, you were signed out everywhere
            {keysRevoked > 0
              ? ` and your ${keysRevoked === 1 ? "API key was" : `${keysRevoked} API keys were`} revoked: create new ones in Settings if you still need them`
              : ""}
            .
          </p>
          <Link href="/login" className="btn btn-primary btn-lg btn-block mt-6">
            Sign in
          </Link>
        </div>
      </AuthCard>
    );
  }

  const mismatch = confirm.length > 0 && confirm !== password;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (password.length < MIN_PASSWORD) {
      setError(`Password must be at least ${MIN_PASSWORD} characters.`);
      return;
    }
    if (password !== confirm) {
      setError("The two passwords don't match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ api_keys_revoked?: number }>("/auth/password/reset", { body: { token, password }, redirectOn401: false });
      setKeysRevoked(r.api_keys_revoked ?? 0);
      setDone(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthCard
      title="Choose a password"
      description="Pick a password for your Virelo account."
      footer={<Link href="/login">Back to sign in</Link>}
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {error ? (
          <Alert kind="danger" action={/expired|invalid/i.test(error) ? <Link href="/forgot-password" className="text-sm font-semibold">New link</Link> : undefined}>
            {error}
          </Alert>
        ) : null}
        <div>
          <label className="label" htmlFor="password">
            New password
          </label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            autoFocus
            required
            minLength={MIN_PASSWORD}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <PasswordHint value={password} />
        </div>
        <div>
          <label className="label" htmlFor="confirm">
            Confirm password
          </label>
          <PasswordInput
            id="confirm"
            autoComplete="new-password"
            required
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            aria-invalid={mismatch}
          />
          {mismatch ? (
            <p className="hint" style={{ color: "var(--danger)" }}>
              Passwords don&apos;t match.
            </p>
          ) : null}
        </div>
        <SubmitButton busy={busy} className="btn btn-primary btn-lg btn-block" busyLabel="Saving…">
          Save password
        </SubmitButton>
      </form>
    </AuthCard>
  );
}
