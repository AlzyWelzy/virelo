// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { AuthCard, AuthLoading } from "@/components/AuthCard";
import { CodeInput, PasswordInput } from "@/components/PasswordInput";
import { IconKey } from "@/components/icons";
import { ProviderMark } from "@/components/ProviderMark";
import { Alert, Field, SubmitButton } from "@/components/ui";
import { api, ApiError, errorMessage, isExternalAppPath, safeNext } from "@/lib/api";
import { DELETION_NOTICE_KEY } from "@/lib/collab";
import { hasMfa, type Me, type SsoProvider } from "@/lib/types";
import { getPasskey, passkeysSupported, webauthnErrorMessage, type PasskeyRequestOptions } from "@/lib/webauthn";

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

/** Fixed messages for the `sso_error` codes the API puts on the redirect back from a provider. */
const SSO_ERRORS: Record<string, { title: string; message: string; kind: "warning" | "danger" }> = {
  expired: {
    title: "Sign-in expired",
    message: "The sign-in took too long or was finished in a different browser. Please try again.",
    kind: "warning",
  },
  cancelled: { title: "Sign-in cancelled", message: "You cancelled signing in with the provider.", kind: "warning" },
  sso_failed: {
    title: "Single sign-on failed",
    message: "Signing in with that provider didn't work. Try again, or sign in another way.",
    kind: "danger",
  },
  provider_unavailable: { title: "Not available", message: "That sign-in option isn't available on this installation.", kind: "danger" },
  domain_not_allowed: {
    title: "Email domain not allowed",
    message: "Accounts from your email domain can't sign in with this provider here.",
    kind: "danger",
  },
  idp_email_unverified: {
    title: "Email address not confirmed",
    message:
      "Your provider didn't confirm your email address. Sign in or sign up with email and password, then connect this provider in Settings.",
    kind: "warning",
  },
  account_exists: {
    title: "Sign in another way first",
    message:
      "A Virelo account already uses this email address, and this provider can't sign in to it on its own. Sign in with your password or passkey, then connect the provider under Settings → Connected accounts.",
    kind: "warning",
  },
  email_conflict: {
    title: "Account already connected",
    message: "An account with this email is already connected to a different login at this provider. Sign in another way.",
    kind: "danger",
  },
  invite_only: { title: "Invitation only", message: "Registration on this Virelo is by invitation only.", kind: "warning" },
  pending_approval: {
    title: "Waiting for approval",
    message: "Your account is waiting for an administrator's approval. You'll get an email when it's approved.",
    kind: "warning",
  },
  email_unverified: { title: "Confirm your email first", message: "Confirm your email address first: check your inbox.", kind: "warning" },
  suspended: { title: "Account suspended", message: "This account is suspended.", kind: "danger" },
  rejected: { title: "Account not approved", message: "This account request was not approved.", kind: "danger" },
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
  const [providers, setProviders] = useState<SsoProvider[]>([]);
  const [canPasskey, setCanPasskey] = useState(false);
  const ssoError = SSO_ERRORS[params.get("sso_error") ?? ""];

  useEffect(() => {
    setCanPasskey(passkeysSupported());
    api<SsoProvider[]>("/auth/sso/providers", { redirectOn401: false })
      .then(setProviders)
      .catch(() => setProviders([]));
  }, []);

  const proceed = useCallback(
    (m: Me) => {
      setMe(m);
      if (isExternalAppPath(next)) {
        if (!m.user.is_superadmin) {
          setStep("not_admin");
          return;
        }
        if (!hasMfa(m)) {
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
        setMe(await api<Me>("/auth/me", { redirectOn401: false }));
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

  const onPasskeyLogin = async () => {
    setBusy(true);
    setError(null);
    try {
      const start = await api<{ flow_id: string; options: PasskeyRequestOptions }>("/auth/passkeys/login/options", {
        method: "POST",
        redirectOn401: false,
      });
      let credential;
      try {
        credential = await getPasskey(start.options);
      } catch (e) {
        throw new Error(webauthnErrorMessage(e));
      }
      const done = await api<{ deletion_cancelled?: boolean }>("/auth/passkeys/login/verify", { body: { flow_id: start.flow_id, credential }, redirectOn401: false });
      if (done.deletion_cancelled) rememberDeletionCancelled();
      await afterAuth();
    } catch (err) {
      setError(err instanceof Error ? err : new Error(errorMessage(err)));
    } finally {
      setBusy(false);
    }
  };

  const onPasskeyMfa = async () => {
    setBusy(true);
    setError(null);
    try {
      const start = await api<{ options: PasskeyRequestOptions }>("/auth/passkeys/mfa/options", { method: "POST", redirectOn401: false });
      let credential;
      try {
        credential = await getPasskey(start.options);
      } catch (e) {
        throw new Error(webauthnErrorMessage(e));
      }
      const done = await api<{ deletion_cancelled?: boolean }>("/auth/passkeys/mfa/verify", { body: { credential }, redirectOn401: false });
      if (done.deletion_cancelled) rememberDeletionCancelled();
      await afterAuth();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401 && /sign in/i.test(err.message)) {
        setStep("credentials");
        setError(new Error("Your sign-in expired. Sign in again."));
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
    const methods = me?.mfa_methods ?? (me?.user.totp_enabled ? ["totp"] : []);
    const usePasskey = methods.includes("passkey");
    const useTotp = methods.includes("totp") || methods.length === 0;
    return (
      <AuthCard
        title="Two-factor authentication"
        description={
          usePasskey && useTotp
            ? "Confirm with your passkey, or enter the 6-digit code from your authenticator app."
            : usePasskey
              ? "Confirm it's you with your passkey."
              : "Enter the 6-digit code from your authenticator app."
        }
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
          {usePasskey ? (
            <button
              type="button"
              className={`btn ${useTotp ? "btn-secondary" : "btn-primary"} btn-lg btn-block`}
              onClick={onPasskeyMfa}
              disabled={busy || !canPasskey}
            >
              {busy && !useTotp ? <span className="spinner" aria-hidden="true" /> : <IconKey size={16} />}
              Use your passkey
            </button>
          ) : null}
          {usePasskey && !canPasskey ? <p className="text-xs text-muted">This browser doesn&apos;t support passkeys.</p> : null}
          {usePasskey && useTotp ? <Divider label="or enter a code" /> : null}
          {useTotp ? (
            <>
              <Field label="Authentication code" htmlFor="mfa-code">
                <CodeInput id="mfa-code" value={code} onChange={setCode} autoFocus={!usePasskey} />
              </Field>
              <SubmitButton busy={busy} disabled={code.length !== 6} className="btn btn-primary btn-lg btn-block">
                Verify
              </SubmitButton>
            </>
          ) : null}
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
        {ssoError && !error ? (
          <Alert kind={ssoError.kind} title={ssoError.title}>
            {ssoError.message}
          </Alert>
        ) : null}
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
      {canPasskey || providers.length ? (
        <div className="mt-5 flex flex-col gap-2.5">
          <Divider label="or" />
          {canPasskey ? (
            <button type="button" className="btn btn-secondary btn-lg btn-block" onClick={onPasskeyLogin} disabled={busy}>
              <IconKey size={16} />
              Sign in with a passkey
            </button>
          ) : null}
          {providers.map((p) => (
            <a
              key={p.slug}
              href={`/api/auth/sso/${encodeURIComponent(p.slug)}/start?next=${encodeURIComponent(next)}`}
              className="btn btn-secondary btn-lg btn-block"
            >
              <ProviderMark kind={p.kind} />
              Continue with {p.display_name}
            </a>
          ))}
        </div>
      ) : null}
    </AuthCard>
  );
}

function Divider({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-3 text-xs text-subtle" role="separator" aria-label={label}>
      <span className="h-px flex-1 bg-border" />
      <span aria-hidden="true">{label}</span>
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}
