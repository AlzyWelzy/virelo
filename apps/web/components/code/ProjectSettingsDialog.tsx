// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { CodeProject, CodingConfig, CommandPolicy } from "@/lib/coding";
import { Alert, ConfirmDialog, Dialog, Field, SubmitButton } from "../ui";
import { ProjectVariables } from "./ProjectVariables";

/** Name, description, the project's trust settings (internet access and command policy) and its variables. */
export function ProjectSettingsDialog({ open, project, canManage, writable, onClose, onSaved, onDeleted }: {
  open: boolean;
  project: CodeProject;
  /** Workspace owner or admin: may change trust settings. */
  canManage: boolean;
  writable: boolean;
  onClose: () => void;
  onSaved: (p: CodeProject) => void;
  onDeleted: () => void;
}) {
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);
  const [network, setNetwork] = useState(project.settings.network);
  const [policy, setPolicy] = useState<CommandPolicy>(project.settings.command_policy);
  const [allowed, setAllowed] = useState(project.settings.allowed_commands.join(" "));
  const [config, setConfig] = useState<CodingConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName(project.name);
    setDescription(project.description);
    setNetwork(project.settings.network);
    setPolicy(project.settings.command_policy);
    setAllowed(project.settings.allowed_commands.join(" "));
    setError(null);
    setBusy(false);
    api<CodingConfig>("/code/config").then(setConfig, () => setConfig(null));
  }, [open, project]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body: Record<string, unknown> = { name: name.trim(), description };
    if (canManage) {
      body.settings = {
        network,
        command_policy: policy,
        allowed_commands: allowed.split(/[\s,]+/).filter(Boolean),
      };
    }
    try {
      onSaved(await api<CodeProject>(`/code/projects/${project.id}`, { method: "PATCH", body }));
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const trustLocked = !canManage;
  return (
    <>
      <Dialog open={open} onClose={() => !busy && onClose()} title="Project settings" wide>
        <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Name" htmlFor="ps-name">
            <input id="ps-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} required disabled={!writable} />
          </Field>
          <Field label="Description" htmlFor="ps-desc">
            <input id="ps-desc" className="input" value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} disabled={!writable} />
          </Field>

          <fieldset className="card flex flex-col gap-3 p-4" disabled={trustLocked}>
            <legend className="px-1 text-sm font-semibold">Trust settings</legend>
            {trustLocked ? <p className="text-xs text-muted">Only workspace owners and admins can change these.</p> : null}
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={network} onChange={(e) => setNetwork(e.target.checked)} disabled={trustLocked || (!config?.network_allowed && !network)} />
              <span>
                Internet access from the sandbox
                <span className="block text-xs text-muted">
                  {config?.network_allowed
                    ? "Lets code in this project download packages and call web services. Other projects and Virelo's own services stay unreachable."
                    : "The administrator has not allowed internet access for code sandboxes on this installation."}
                </span>
              </span>
            </label>
            <Field label="Commands" htmlFor="ps-policy" hint="Applies to the terminal, the Run panel and the coding assistant. The sandbox's limits apply either way.">
              <select id="ps-policy" className="select" value={policy} onChange={(e) => setPolicy(e.target.value as CommandPolicy)}>
                <option value="open">Any command (terminal available)</option>
                <option value="allowlist">Only the commands listed below (no terminal)</option>
                <option value="off">No commands (files and git only)</option>
              </select>
            </Field>
            {policy === "allowlist" ? (
              <Field label="Allowed commands" htmlFor="ps-allowed" hint="Program names separated by spaces, e.g. pytest npm make.">
                <input id="ps-allowed" className="input font-mono" value={allowed} onChange={(e) => setAllowed(e.target.value)} />
              </Field>
            ) : null}
          </fieldset>

          <div className="flex flex-wrap items-center justify-between gap-2">
            {writable ? (
              <button type="button" className="btn btn-danger-ghost" onClick={() => setConfirmDelete(true)} disabled={busy}>
                Delete project
              </button>
            ) : (
              <span />
            )}
            <div className="flex gap-2">
              <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
                {writable ? "Cancel" : "Close"}
              </button>
              {writable ? (
                <SubmitButton busy={busy} disabled={!name.trim()}>
                  Save
                </SubmitButton>
              ) : null}
            </div>
          </div>
        </form>
        {project.status === "ready" ? (
          <div className="mt-4">
            <ProjectVariables projectId={project.id} writable={writable} />
          </div>
        ) : null}
      </Dialog>
      <ConfirmDialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        danger
        title={`Delete ${project.name}?`}
        confirmLabel="Delete project"
        onConfirm={async () => {
          await api(`/code/projects/${project.id}`, { method: "DELETE" });
          onDeleted();
        }}
      >
        The project&apos;s files and git history on this server are deleted. Anything pushed to GitHub stays there.
      </ConfirmDialog>
    </>
  );
}
