// SPDX-License-Identifier: AGPL-3.0-or-later
import type { ReactNode } from "react";
import { Logo } from "./ui";

export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="auth-backdrop flex min-h-dvh flex-col">
      <main className="flex flex-1 items-center justify-center px-4 py-10">
        <div className="w-full max-w-[26rem]">
          <div className="mb-7 flex flex-col items-center text-center">
            <Logo size={36} />
            <p className="mt-3 text-sm text-muted">One intelligence. An entire digital workforce.</p>
          </div>
          {children}
        </div>
      </main>
      <footer className="px-4 pb-6 text-center text-xs text-subtle">
        Free and open-source · self-hosted · AGPL-3.0
      </footer>
    </div>
  );
}

export function AuthCard({ title, description, children, footer }: {
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <>
      <div className="card p-6 sm:p-7" style={{ boxShadow: "var(--shadow-md)" }}>
        <h1 className="text-xl font-bold tracking-tight">{title}</h1>
        {description ? <p className="mt-1.5 text-sm text-muted">{description}</p> : null}
        <div className="mt-6">{children}</div>
      </div>
      {footer ? <div className="mt-5 text-center text-sm text-muted">{footer}</div> : null}
    </>
  );
}

export function AuthLoading() {
  return (
    <div className="card flex min-h-64 items-center justify-center p-7" role="status">
      <span className="spinner text-accent" aria-hidden="true" style={{ width: "1.5rem", height: "1.5rem" }} />
      <span className="sr-only">Loading…</span>
    </div>
  );
}
