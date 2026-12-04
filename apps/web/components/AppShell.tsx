// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { usePathname } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { AppProvider, useApp } from "@/lib/app-context";
import { NotificationBell } from "./collab/Notifications";
import { IconMenu } from "./icons";
import { CommandPalette } from "./search/CommandPalette";
import { Shortcuts } from "./search/Shortcuts";
import { Sidebar } from "./Sidebar";
import { ErrorState, LogoMark } from "./ui";

function Frame({ children }: { children: ReactNode }) {
  const { sidebarOpen, setSidebarOpen } = useApp();
  const pathname = usePathname();

  useEffect(() => {
    setSidebarOpen(false);
  }, [pathname, setSidebarOpen]);

  useEffect(() => {
    if (!sidebarOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setSidebarOpen(false);
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [sidebarOpen, setSidebarOpen]);

  return (
    <div className="flex h-dvh overflow-hidden">
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <aside className="hidden w-[17.5rem] shrink-0 border-r border-border bg-surface-2 md:block" aria-label="Sidebar">
        <Sidebar />
      </aside>
      {sidebarOpen ? (
        <div className="fixed inset-0 z-40 md:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <div className="absolute inset-0" style={{ background: "var(--overlay)" }} onClick={() => setSidebarOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-[86vw] max-w-[19rem] border-r border-border bg-surface-2" style={{ boxShadow: "var(--shadow-lg)" }}>
            <Sidebar />
          </aside>
        </div>
      ) : null}
      <main id="main" className="flex min-w-0 flex-1 flex-col">
        {children}
      </main>
      <CommandPalette />
      <Shortcuts />
    </div>
  );
}

/** Page header with the mobile menu button; desktop shows the sidebar instead. */
export function TopBar({ title, children, border = true }: { title?: ReactNode; children?: ReactNode; border?: boolean }) {
  const { setSidebarOpen } = useApp();
  return (
    <header className={`flex h-14 shrink-0 items-center gap-2 px-3 sm:px-5 ${border ? "border-b border-border" : ""}`}>
      <button type="button" className="icon-btn md:hidden" onClick={() => setSidebarOpen(true)} aria-label="Open sidebar">
        <IconMenu size={20} />
      </button>
      <div className="min-w-0 flex-1 truncate text-[0.95rem] font-semibold">{title}</div>
      <div className="flex shrink-0 items-center gap-1.5">
        {children}
        <NotificationBell />
      </div>
    </header>
  );
}

function BootLoading() {
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-4" role="status">
      <div className="animate-pulse">
        <LogoMark size={44} />
      </div>
      <span className="text-sm text-muted">Loading Virelo…</span>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <AppProvider
      loading={<BootLoading />}
      error={(message, retry) => (
        <div className="flex h-dvh items-center justify-center">
          <ErrorState title="Virelo couldn't load" message={message} onRetry={retry} />
        </div>
      )}
    >
      <Frame>{children}</Frame>
    </AppProvider>
  );
}
