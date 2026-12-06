// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import type { CodeProject } from "@/lib/coding";
import { IconCode, IconGitBranch } from "../icons";
import { DropdownMenu } from "../ui";

type SessionRef = { id: string; title: string; branch: string; status: "active" | "archived" };

/** Chat header control: attach a code project to the conversation, so the coder specialist works on it. A coding
 * session's conversation stays on its project: it shows the session and links to it in the IDE instead. */
export function ProjectAttach({ conversationId, workspaceId, writable }: { conversationId: string; workspaceId: string; writable: boolean }) {
  const [project, setProject] = useState<CodeProject | null>(null);
  const [session, setSession] = useState<SessionRef | null>(null);
  const [projects, setProjects] = useState<CodeProject[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setProject(null);
    setSession(null);
    api<{ project: CodeProject | null; session: SessionRef | null }>(`/conversations/${conversationId}/project`)
      .then((r) => {
        if (!live) return;
        setProject(r.project);
        setSession(r.session);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [conversationId]);

  const loadProjects = () => {
    if (projects) return;
    api<CodeProject[]>(`/workspaces/${workspaceId}/code/projects`).then(
      (ps) => setProjects(ps.filter((p) => p.status === "ready")),
      (e) => setError(errorMessage(e)),
    );
  };

  const attach = async (id: string | null) => {
    setError(null);
    try {
      const r = await api<{ project: CodeProject | null }>(`/conversations/${conversationId}/project`, { method: "PUT", body: { project_id: id } });
      setProject(r.project);
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  if (project && session) {
    return (
      <Link
        href={`/w/${workspaceId}/code/${project.id}?session=${encodeURIComponent(session.id)}`}
        className="btn btn-sm btn-secondary max-w-56 no-underline"
        title={`Coding session on ${project.name}, branch ${session.branch}${session.status === "archived" ? " (archived)" : ""}. Open it in the IDE.`}
      >
        <IconGitBranch size={14} /> <span className="hidden truncate sm:inline">{project.name}: {session.branch}</span>
      </Link>
    );
  }
  if (!writable && !project) return null;
  const label = project ? project.name : "Attach project";
  return (
    <div onFocusCapture={loadProjects} onMouseEnter={loadProjects}>
      <DropdownMenu
        label={project ? `Code project: ${project.name}` : "Attach a code project"}
        align="right"
        triggerClassName={`btn btn-sm ${project ? "btn-secondary" : "btn-ghost"} max-w-48`}
        trigger={
          <>
            <IconCode size={14} /> <span className="hidden truncate sm:inline">{label}</span>
          </>
        }
      >
        {(close) => (
          <>
            {error ? <div className="px-3 py-2 text-xs text-[var(--danger)]">{error}</div> : null}
            {project ? (
              <Link role="menuitem" className="menu-item" href={`/w/${workspaceId}/code/${project.id}`} onClick={close}>
                Open {project.name} in the IDE
              </Link>
            ) : null}
            {writable ? (
              <>
                {projects === null ? <div className="px-3 py-2 text-xs text-muted">Loading projects…</div> : null}
                {projects?.length === 0 ? <div className="px-3 py-2 text-xs text-muted">No ready projects in this workspace.</div> : null}
                {projects
                  ?.filter((p) => p.id !== project?.id)
                  .map((p) => (
                    <button key={p.id} type="button" role="menuitem" className="menu-item" onClick={() => (close(), attach(p.id))}>
                      Work on {p.name}
                    </button>
                  ))}
                {project ? (
                  <>
                    <div className="menu-sep" />
                    <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), attach(null))}>
                      Detach project
                    </button>
                  </>
                ) : null}
              </>
            ) : null}
          </>
        )}
      </DropdownMenu>
    </div>
  );
}
