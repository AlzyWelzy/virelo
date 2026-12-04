// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { canWrite, type Workspace } from "@/lib/types";
import type { Onboarding as OnboardingState } from "@/lib/workspaceui";
import { IconCheck, IconX } from "../icons";
import { IconCircle } from "../search/icons";

const dismissKey = (userId: string) => `virelo.onboarding.dismissed.${userId}`;

/** Prompt that the new chat opens with for the web-search step. */
export const WEB_SEARCH_PROMPT = "Search the web for this week's most important open-source AI news and summarise it with sources.";

/**
 * First-run checklist: create a workspace, add a document, ask a question with web search. State comes from
 * the server (GET /me/onboarding: derived from what the user did); dismissing it is remembered in this browser.
 */
export function Onboarding({ workspace }: { workspace: Workspace | null }) {
  const { me } = useApp();
  const [state, setState] = useState<OnboardingState | null>(null);
  const [dismissed, setDismissed] = useState(true);

  useEffect(() => {
    try {
      setDismissed(window.localStorage.getItem(dismissKey(me.user.id)) === "1");
    } catch {
      setDismissed(false);
    }
    api<OnboardingState>("/me/onboarding")
      .then(setState)
      .catch(() => setState(null));
  }, [me.user.id]);

  if (!state || dismissed) return null;
  const writable = workspace ? canWrite(workspace.role) : false;
  const steps: { done: boolean; title: string; text: string; href: string | null; cta: string }[] = [
    {
      done: state.workspace,
      title: "Create a workspace",
      text: "Workspaces keep conversations, files and members together, per team or project.",
      href: null,
      cta: "Use “Create workspace” in the workspace menu",
    },
    {
      done: state.upload,
      title: "Upload a document",
      text: "Add a PDF, Word file or web page to Knowledge so answers can cite it, or attach a file to a message.",
      href: workspace && writable ? `/w/${workspace.id}/knowledge` : null,
      cta: "Open Knowledge",
    },
    {
      done: state.web_search,
      title: "Ask a question with web search",
      text: "Virelo searches the web with its own search engine, reads the pages and lists its sources.",
      href: workspace && writable ? `/?prompt=${encodeURIComponent(WEB_SEARCH_PROMPT)}` : null,
      cta: "Try it",
    },
  ];
  const done = steps.filter((s) => s.done).length;
  if (done === steps.length) return null;

  const dismiss = () => {
    setDismissed(true);
    try {
      window.localStorage.setItem(dismissKey(me.user.id), "1");
    } catch {
      /* private mode: hidden for this visit only */
    }
  };

  return (
    <section aria-labelledby="onboarding-title" className="card p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 id="onboarding-title" className="text-base font-semibold">
            Get started
          </h2>
          <p className="mt-0.5 text-sm text-muted">
            {done} of {steps.length} done
          </p>
        </div>
        <button type="button" className="icon-btn -mr-1 -mt-1" onClick={dismiss} aria-label="Hide the getting-started checklist">
          <IconX size={16} />
        </button>
      </div>
      <div
        className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-surface-3"
        role="progressbar"
        aria-label="Getting started progress"
        aria-valuemin={0}
        aria-valuemax={steps.length}
        aria-valuenow={done}
      >
        <div className="h-full rounded-full bg-accent" style={{ width: `${(done / steps.length) * 100}%` }} />
      </div>
      <ol className="mt-4 space-y-3">
        {steps.map((s) => (
          <li key={s.title} className="flex items-start gap-3">
            <span
              className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full ${s.done ? "bg-success text-white" : "text-subtle"}`}
              aria-hidden="true"
            >
              {s.done ? <IconCheck size={14} /> : <IconCircle size={20} />}
            </span>
            <div className="min-w-0 flex-1">
              <div className={`text-sm font-semibold ${s.done ? "text-muted line-through" : ""}`}>
                {s.title}
                <span className="sr-only">{s.done ? " (done)" : " (not done yet)"}</span>
              </div>
              {!s.done ? <p className="mt-0.5 text-sm text-muted">{s.text}</p> : null}
            </div>
            {!s.done ? (
              s.href ? (
                <Link href={s.href} className="btn btn-secondary btn-sm shrink-0">
                  {s.cta}
                </Link>
              ) : (
                <span className="hidden max-w-[12rem] shrink-0 text-right text-xs text-muted sm:block">{s.cta}</span>
              )
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}
