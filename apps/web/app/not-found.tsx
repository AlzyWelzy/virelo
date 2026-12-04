// SPDX-License-Identifier: AGPL-3.0-or-later
import Link from "next/link";
import { LogoMark } from "@/components/ui";

export default function NotFound() {
  return (
    <main className="auth-backdrop flex min-h-dvh flex-col items-center justify-center px-6 text-center">
      <LogoMark size={44} />
      <p className="mt-6 text-sm font-semibold uppercase tracking-wider text-accent">404</p>
      <h1 className="mt-1 text-2xl font-bold tracking-tight">Page not found</h1>
      <p className="mt-2 max-w-sm text-sm text-muted">The page you were looking for doesn&apos;t exist or has moved.</p>
      <Link href="/" className="btn btn-primary mt-6">
        Back to Virelo
      </Link>
    </main>
  );
}
