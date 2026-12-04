// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { AuthCard, AuthLoading } from "@/components/AuthCard";
import { CodeInput, PasswordInput } from "@/components/PasswordInput";
import { Alert, Field, SubmitButton } from "@/components/ui";
import { api, ApiError, errorMessage, isExternalAppPath, safeNext } from "@/lib/api";
import { DELETION_NOTICE_KEY } from "@/lib/collab";
import type { Me } from "@/lib/types";

type Step = "checking" | "credentials" | "mfa" | "not_admin";

/** Signing in cancelled a scheduled account deletion: the app shows a one-time notice after redirecting. */
function rememberDeletionCancelled() {
  try {
    window.sessionStorage.setItem(DELETION_NOTICE_KEY, "1");
  } catch {
    /* storage unavailable: the notice is a courtesy */
  }
}

const STATUS_TITLES: Record<string, { title: string; kind: "warning" | "danger" }> = {
  email_unverified: { title: "Confirm your email first", kind: "warning" },
  pending_approval: { title: "Waiting for approval", kind: "warning" },
  suspended: { title: "Account suspended", kind: "danger" },
  rejected: { title: "Account not approved", kind: "danger" },
};

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const [step, setStep] = useState<Step>("checking");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [me, setMe] = useState<Me | null>(null);

  const proceed = useCallback(
    (m: Me) => {
      setMe(m);
      if (isExternalAppPath(next)) {
        if (!m.user.is_superadmin) {
          setStep("not_admin");
          return;
        }
        if (!m.user.totp_enabled) {
          window.location.href = `/settings?admin=1&next=${encodeURIComponent(next)}`;
          return;
        }
        window.location.href = next;
        return;
      }
      router.replace(next);
    },
    [next, router],
  );

  // Already signed in? Skip the form (or jump straight to the code step).
  useEffect(() => {
    let cancelled = false;
    api<Me>("/auth/me", { redirectOn401: false })
      .then((m) => {
        if (cancelled) return;
        if (!m.mfa_verified) {
          setMe(m);
          setStep("mfa");
        } else proceed(m);
      })
      .catch(() => {
        if (!cancelled) setStep("credentials");
      });
    return () => {
      cancelled = true;
    };
  }, [proceed]);

  const afterAuth = async () => {
    const m = await api<Me>("/auth/me", { redirectOn401: false });
    proceed(m);
  };

  const onCredentials = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await api<{ mfa_required: boolean; deletion_cancelled?: boolean }>("/auth/login", {
        body: { email: email.trim(), password },
        redirectOn401: false,
      });
      if (res.deletion_cancelled) rememberDeletionCancelled();
      if (res.mfa_required) {
        setCode("");
        setStep("mfa");
      } else {
        await afterAuth();
      }
    } catch (err) {
      setError(err instanceof Error ? err : new Error(errorMessage(err)));
    } finally {
      setBusy(false);
    }
  };

  const onMfa = async (e: FormEvent) => {
    e.preventDefault();
    if (code.length !== 6) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api<{ ok: boolean; deletion_cancelled?: boolean }>("/auth/login/mfa", { body: { code }, redirectOn401: false });
      if (res.deletion_cancelled) rememberDeletionCancelled();
      await afterAuth();
    } catch (err) {
      setCode("");
      if (err instanceof ApiError && err.status === 401 && /sign in first/i.test(err.message)) {
        setStep("credentials");
        setError(new Error("Your sign-in expired. Enter your email and password again."));
      } else setError(err instanceof Error ? err : new Error(errorMessage(err)));
    } finally {
      setBusy(false);
    }
  };

  const switchAccount = async () => {
    setBusy(true);
    try {
      await api("/auth/logout", { method: "POST", redirectOn401: false });
    } catch {
      /* signing out is best-effort */
    }
    setBusy(false);
    setMe(null);
    setError(null);
    setPassword("");
    setCode("");
    setStep("credentials");
  };

  const qs = params.get("next") ? `?next=${encodeURIComponent(next)}` : "";

  if (step === "checking") return <AuthLoading />;

  if (step === "not_admin") {
    return (
      <AuthCard title="Administrator access required" description={`You're signed in as ${me?.user.email ?? "a user"}, which isn't an administrator account.`}>
        <div className="flex flex-col gap-2.5">
          <button type="button" className="btn btn-primary btn-lg btn-block" onClick={switchAccount} disabled={busy}>
            Sign in with a different account
          </button>
          <Link href="/" className="btn btn-secondary btn-lg btn-block">
            Continue to Virelo
          </Link>
        </div>
      </AuthCard>
    );
  }

  if (step === "mfa") {
    return (
      <AuthCard
        title="Two-factor authentication"
        description="Enter the 6-digit code from your authenticator app."
        footer={
          <button type="button" className="btn btn-ghost btn-sm" onClick={switchAccount} disabled={busy}>
            Use a different account
          </button>
        }
      >
        <form onSubmit={onMfa} className="flex flex-col gap-4" noValidate>
          {me ? (
            <p className="-mt-2 text-sm text-muted">
              Signing in as <span className="font-semibold text-fg">{me.user.email}</span>
            </p>
          ) : null}
          {error ? <Alert kind="danger">{error.message}</Alert> : null}
          <Field label="Authentication code" htmlFor="mfa-code">
            <CodeInput id="mfa-code" value={code} onChange={setCode} />
          </Field>
          <SubmitButton busy={busy} disabled={code.length !== 6} className="btn btn-primary btn-lg btn-block">
            Verify
          </SubmitButton>
        </form>
      </AuthCard>
    );
  }

  const status = error instanceof ApiError && error.code ? STATUS_TITLES[error.code] : undefined;

  return (
    <AuthCard
      title="Sign in"
      description="Welcome back. Sign in to continue to Virelo."
      footer={
        <>
          New here?{" "}
          <Link href={`/signup${qs}`} className="font-semibold">
            Create an account
          </Link>
        </>
      }
    >
      <form onSubmit={onCredentials} className="flex flex-col gap-4">
        {error ? (
          status ? (
            <Alert kind={status.kind} title={status.title}>
              {error.message}
            </Alert>
          ) : (
            <Alert kind="danger">{error.message}</Alert>
          )
        ) : null}
        <Field label="Email" htmlFor="email">
          <input
            id="email"
            className="input"
            type="email"
            autoComplete="username"
            autoFocus
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </Field>
        <div>
          <div className="mb-1.5 flex items-baseline justify-between">
            <label className="label mb-0" htmlFor="password">
              Password
            </label>
            <Link href="/forgot-password" className="text-xs font-semibold">
              Forgot password?
            </Link>
          </div>
          <PasswordInput id="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </div>
        <SubmitButton busy={busy} className="btn btn-primary btn-lg btn-block" busyLabel="Signing in…">
          Sign in
        </SubmitButton>
      </form>
    </AuthCard>
  );
}
