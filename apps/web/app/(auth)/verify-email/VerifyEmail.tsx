// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { AuthCard, AuthLoading } from "@/components/AuthCard";
import { IconAlert, IconCheckCircle, IconClock } from "@/components/icons";
import { api, errorMessage } from "@/lib/api";

type Result = { status: "active" | "pending_approval" } | { error: string };

// Tokens are single-use: make sure a token is submitted only once even if the effect re-runs.
const inflight = new Map<string, Promise<Result>>();

function verify(token: string): Promise<Result> {
  let p = inflight.get(token);
  if (!p) {
    p = api<{ status: "active" | "pending_approval" }>("/auth/verify-email", { body: { token }, redirectOn401: false })
      .then((r) => ({ status: r.status }) as Result)
      .catch((e) => ({ error: errorMessage(e) }));
    inflight.set(token, p);
  }
  return p;
}

export function VerifyEmail() {
  const token = useSearchParams().get("token") ?? "";
  const [result, setResult] = useState<Result | null>(token ? null : { error: "This link is missing its token. Open the link from your email again." });

  useEffect(() => {
    if (!token) return;
    let alive = true;
    verify(token).then((r) => alive && setResult(r));
    return () => {
      alive = false;
    };
  }, [token]);

  if (!result) return <AuthLoading />;

  if ("error" in result) {
    return (
      <AuthCard title="We couldn't confirm your email" footer={<Link href="/login">Go to sign in</Link>}>
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-danger-soft text-danger">
            <IconAlert size={26} />
          </div>
          <p className="text-sm text-muted">{result.error}</p>
          <p className="mt-3 text-sm text-muted">
            Confirmation links expire after 48 hours and work once. If you already confirmed, just sign in.
          </p>
        </div>
      </AuthCard>
    );
  }

  if (result.status === "active") {
    return (
      <AuthCard title="Email confirmed">
        <div className="flex flex-col items-center text-center">
          <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-success-soft text-success">
            <IconCheckCircle size={26} />
          </div>
          <p className="text-sm text-muted">Your account is ready. Sign in to start using Virelo.</p>
          <Link href="/login" className="btn btn-primary btn-lg btn-block mt-6">
            Sign in
          </Link>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard title="Email confirmed" footer={<Link href="/login">Back to sign in</Link>}>
      <div className="flex flex-col items-center text-center">
        <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-warning-soft text-warning">
          <IconClock size={26} />
        </div>
        <p className="font-semibold">Waiting for approval</p>
        <p className="mt-1.5 text-sm text-muted">
          Thanks for confirming. An administrator needs to approve your account before you can sign in. You&apos;ll get an
          email as soon as that happens.
        </p>
      </div>
    </AuthCard>
  );
}
