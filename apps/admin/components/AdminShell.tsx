// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, errorMessage, redirectToMfaSetup } from "@/lib/api";
import { hasMfa, type Me } from "@/lib/types";
import {
  IconActivity,
  IconAlert,
  IconArrowLeft,
  IconBox,
  IconBrain,
  IconChart,
  IconClock,
  IconCpu,
  IconGauge,
  IconGlobe,
  IconKey,
  IconLayers,
  IconList,
  IconLogout,
  IconMail,
  IconMenu,
  IconSliders,
  IconTrash,
  IconMonitor,
  IconSend,
  IconUserPlus,
  IconUsers,
  IconX,
} from "./icons";
import { OpsBanner } from "./ops";
import { Avatar, ErrorState, LoadingState, Logo } from "./ui";

const MeContext = createContext<Me | null>(null);

/** The signed-in administrator (available inside the shell). */
export function useMe(): Me | null {
  return useContext(MeContext);
}

const NAV = [
  { href: "/", label: "Overview", icon: IconGauge },
  { href: "/users", label: "Users", icon: IconUsers },
  { href: "/runs", label: "Runs", icon: IconActivity },
  { href: "/incidents", label: "Incidents", icon: IconAlert },
  { href: "/status", label: "Service status", icon: IconMonitor },
  { href: "/jobs", label: "Jobs", icon: IconLayers },
  { href: "/models", label: "Models", icon: IconBox },
  { href: "/gateway", label: "Model gateway", icon: IconCpu },
  { href: "/capacity", label: "Capacity", icon: IconCpu },
  { href: "/usage", label: "Usage", icon: IconChart },
  { href: "/quotas", label: "Quotas", icon: IconSliders },
  { href: "/audit", label: "Audit log", icon: IconList },
  { href: "/email", label: "Email", icon: IconMail },
  { href: "/signup", label: "Sign-up", icon: IconUserPlus },
  { href: "/identity", label: "Sign-in providers", icon: IconKey },
  { href: "/social", label: "Social platforms", icon: IconSend },
  { href: "/external-ai", label: "External AI", icon: IconBrain },
  { href: "/hub", label: "Community Hub", icon: IconGlobe },
  { href: "/deletions", label: "Account deletions", icon: IconTrash },
  { href: "/retention", label: "Data retention", icon: IconClock },
];

function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(href + "/");
}

export function AdminShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() || "/";
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [denied, setDenied] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [signingOut, setSigningOut] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api<Me>("/api/auth/me")
      .then((m) => {
        if (cancelled) return;
        if (!m.mfa_verified) {
          window.location.href = `/login?step=mfa&next=${encodeURIComponent(window.location.pathname)}`;
          return;
        }
        if (!m.user.is_superadmin) {
          setDenied(true);
          setMe(m);
          return;
        }
        if (!hasMfa(m)) {
          redirectToMfaSetup();
          return;
        }
        setMe(m);
      })
      .catch((e) => {
        if (!cancelled) setError(e instanceof ApiError ? e.message : errorMessage(e));
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  // Close the mobile drawer on navigation.
  useEffect(() => setDrawer(false), [pathname]);

  const signOut = async () => {
    setSigningOut(true);
    try {
      await api("/api/auth/logout", { method: "POST", redirectOn401: false });
    } catch {
      /* signing out anyway */
    }
    window.location.href = "/login";
  };

  if (error) {
    return (
      <div className="flex min-h-dvh items-center justify-center p-6">
        <div className="card w-full max-w-md">
          <ErrorState title="Can't load the admin console" message={error} onRetry={() => setAttempt((a) => a + 1)} />
        </div>
      </div>
    );
  }

  if (!me) {
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-6 p-6">
        <Logo subtitle="Admin console" />
        <LoadingState label="Checking your administrator session…" className="min-h-0 p-0" />
      </div>
    );
  }

  if (denied) {
    return (
      <div className="auth-backdrop flex min-h-dvh items-center justify-center p-6">
        <div className="card w-full max-w-md p-8 text-center">
          <div className="mb-6 flex justify-center">
            <Logo subtitle="Admin console" />
          </div>
          <h1 className="text-lg font-semibold">Administrator access required</h1>
          <p className="mt-2 text-sm text-muted">
            You are signed in as <strong className="text-fg">{me.user.email}</strong>, which is not an administrator account.
          </p>
          <div className="mt-6 flex flex-wrap justify-center gap-2">
            <a href="/" className="btn btn-primary">
              Back to Virelo
            </a>
            <button type="button" className="btn btn-secondary" onClick={signOut} disabled={signingOut}>
              Sign in as someone else
            </button>
          </div>
        </div>
      </div>
    );
  }

  const sidebar = (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center justify-between px-4">
        <Link href="/" className="rounded-md no-underline">
          <Logo subtitle="Admin console" />
        </Link>
        <button type="button" className="icon-btn lg:hidden" onClick={() => setDrawer(false)} aria-label="Close navigation">
          <IconX size={18} />
        </button>
      </div>
      <nav aria-label="Admin sections" className="scroll-thin flex-1 overflow-y-auto px-3 py-2">
        <ul className="flex flex-col gap-0.5">
          {NAV.map(({ href, label, icon: Icon }) => {
            const active = isActive(pathname, href);
            return (
              <li key={href}>
                <Link
                  href={href}
                  aria-current={active ? "page" : undefined}
                  className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium no-underline transition-colors ${
                    active ? "bg-accent-soft text-accent-soft-fg" : "text-muted hover:bg-surface-2 hover:text-fg"
                  }`}
                >
                  <Icon size={18} />
                  {label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="border-t border-border p-3">
        <a href="/" className="flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-muted no-underline hover:bg-surface-2 hover:text-fg">
          <IconArrowLeft size={18} />
          Back to Virelo
        </a>
        <p className="px-3 pt-3 text-xs leading-relaxed text-subtle">Free and open-source · self-hosted · AGPL-3.0</p>
      </div>
    </div>
  );

  return (
    <MeContext.Provider value={me}>
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[100] focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        Skip to content
      </a>
      <div className="flex min-h-dvh">
        <aside className="sticky top-0 hidden h-dvh w-64 shrink-0 border-r border-border bg-surface lg:block">{sidebar}</aside>

        {drawer ? (
          <div className="fixed inset-0 z-50 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
            <div className="absolute inset-0" style={{ background: "var(--overlay)" }} onClick={() => setDrawer(false)} />
            <aside className="absolute inset-y-0 left-0 w-72 max-w-[85vw] border-r border-border bg-surface shadow-xl">{sidebar}</aside>
          </div>
        ) : null}

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-30 flex h-16 items-center gap-3 border-b border-border px-4 backdrop-blur sm:px-6" style={{ background: "color-mix(in srgb, var(--bg) 85%, transparent)" }}>
            <button type="button" className="icon-btn lg:hidden" onClick={() => setDrawer(true)} aria-label="Open navigation" aria-expanded={drawer}>
              <IconMenu size={20} />
            </button>
            <div className="lg:hidden">
              <Logo size={24} />
            </div>
            <div className="flex-1" />
            <a href="/" className="btn btn-ghost btn-sm hidden sm:inline-flex">
              <IconArrowLeft size={14} />
              Back to Virelo
            </a>
            <div className="flex items-center gap-2.5 rounded-full border border-border bg-surface py-1 pl-1 pr-1 sm:pr-3">
              <Avatar name={me.user.name} email={me.user.email} size={28} />
              <div className="hidden min-w-0 leading-tight sm:block">
                <div className="max-w-[14rem] truncate text-sm font-medium">{me.user.name || me.user.email}</div>
                <div className="text-[0.7rem] font-semibold uppercase tracking-wide text-teal">Superadmin</div>
              </div>
            </div>
            <button type="button" className="icon-btn" onClick={signOut} disabled={signingOut} aria-label="Sign out" title="Sign out">
              {signingOut ? <span className="spinner" aria-hidden="true" /> : <IconLogout size={18} />}
            </button>
          </header>
          <main id="main" className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6 sm:py-8">
            <OpsBanner />
            {children}
          </main>
        </div>
      </div>
    </MeContext.Provider>
  );
}
