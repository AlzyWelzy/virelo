// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { isActiveExport, type DataExport, type Retention } from "@/lib/collab";
import { useJobStream } from "@/lib/jobs";
import { canManage, isActiveJob, type Job, type Workspace } from "@/lib/types";
import { IconUpload } from "../icons";
import { FilePickerButton, UploadList, useUploads } from "../files/Uploads";
import { Alert, ConfirmDialog, ErrorState, ProgressBar, Section, SubmitButton } from "../ui";
import { ExportList, usePollWhileActive } from "./AccountData";
import { IconArchive } from "./icons";

/* ------------------------------------------------------------------ export and import */

type ImportStats = {
  conversations?: number;
  messages?: number;
  assets?: number;
  collections?: number;
  knowledge_documents?: number;
  sha256_mismatches?: number;
  source_workspace?: string;
};

function plural(n: number | undefined, one: string, many = `${one}s`) {
  const v = n ?? 0;
  return `${v} ${v === 1 ? one : many}`;
}

function ImportResult({ job, wsId }: { job: Job; wsId: string }) {
  if (job.status === "succeeded") {
    const s = ((job.output ?? {}) as { imported?: ImportStats }).imported ?? {};
    return (
      <Alert kind="success" title="Import finished">
        Added {plural(s.conversations, "conversation")} ({plural(s.messages, "message")}), {plural(s.assets, "file")} and{" "}
        {plural(s.collections, "knowledge collection")}
        {s.source_workspace ? ` from “${s.source_workspace}”` : ""}.{" "}
        {s.knowledge_documents ? `${plural(s.knowledge_documents, "document")} are being re-indexed in Knowledge. ` : ""}
        {s.sha256_mismatches ? `${plural(s.sha256_mismatches, "file")} did not match the checksum in the archive. ` : ""}
        <Link href={`/w/${wsId}/files`}>Open Files</Link>
      </Alert>
    );
  }
  return (
    <Alert kind={job.status === "cancelled" ? "warning" : "danger"} title={job.status === "cancelled" ? "Import cancelled" : "Import failed"}>
      {job.error || "The archive could not be imported. Nothing was added."}
    </Alert>
  );
}

function ExportImport({ ws }: { ws: Workspace }) {
  const [items, setItems] = useState<DataExport[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<DataExport | null>(null);
  const [importJob, setImportJob] = useState<string | null>(null);
  const [finished, setFinished] = useState<Job | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await api<DataExport[]>(`/workspaces/${ws.id}/exports`));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);
  usePollWhileActive(items, load);

  const start = async () => {
    setBusy(true);
    setActionError(null);
    try {
      const e = await api<DataExport>(`/workspaces/${ws.id}/export`, { method: "POST" });
      setItems((cur) => [e, ...(cur ?? [])]);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const uploads = useUploads<undefined>(ws.id, async (asset) => {
    if (asset.mime !== "application/zip") throw new Error("That file is not a ZIP archive from a Virelo workspace export.");
    const job = await api<Job>(`/workspaces/${ws.id}/import`, { body: { asset_id: asset.id, delete_archive: true } });
    setFinished(null);
    setImportJob(job.id);
  });

  const job = useJobStream(importJob, (j) => {
    setFinished(j);
    setImportJob(null);
  });

  const exporting = items?.some((e) => isActiveExport(e.status)) ?? false;
  const importing = importJob !== null || uploads.busy;

  return (
    <Section
      id="data"
      title="Export and import"
      description="Move a workspace between Virelo installations. The archive holds conversations, files and knowledge collections; members and comments stay behind."
    >
      <div className="flex flex-col gap-5">
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className="btn btn-primary" onClick={start} disabled={busy || exporting} aria-busy={busy}>
              {busy ? <span className="spinner" aria-hidden="true" /> : <IconArchive size={15} />}
              Export workspace
            </button>
            <span className="text-xs text-muted">Only you can download your exports. Kept for 7 days.</span>
          </div>
          {actionError ? <Alert kind="danger">{actionError}</Alert> : null}
          {error ? (
            <ErrorState title="Couldn't load exports" message={error} onRetry={load} className="py-4" />
          ) : items === null ? (
            <div className="skeleton h-12" role="status" aria-label="Loading exports" />
          ) : items.length ? (
            <ExportList items={items} onDelete={setDeleting} />
          ) : null}
        </div>

        <div className="flex flex-col gap-3 border-t border-border pt-5">
          <div>
            <h3 className="text-sm font-semibold">Import an archive</h3>
            <p className="mt-0.5 text-sm text-muted">
              Adds the conversations, files and knowledge from a workspace export to <span className="font-medium text-fg">{ws.name}</span>.
              Nothing here is replaced. Knowledge documents are re-indexed afterwards.
            </p>
          </div>
          <div>
            <FilePickerButton
              onFiles={(files) => uploads.add(files.slice(0, 1), undefined)}
              multiple={false}
              accept=".zip,application/zip"
              disabled={importing}
              className="btn btn-secondary"
            >
              <IconUpload size={15} /> Choose a .zip to import
            </FilePickerButton>
          </div>
          <UploadList
            items={uploads.items}
            onCancel={uploads.cancel}
            onRetry={uploads.retry}
            onDismiss={uploads.dismiss}
            onClearFinished={uploads.clearFinished}
          />
          {importJob ? (
            <div className="rounded-xl border border-border p-3">
              <p className="mb-2 text-sm font-medium">
                {job?.status === "queued" || !job ? "Waiting for a worker…" : `Importing${job.output?.note ? `: ${job.output.note}` : "…"}`}
              </p>
              <ProgressBar value={job && isActiveJob(job.status) && job.status === "running" ? job.progress : null} label="Import progress" />
            </div>
          ) : null}
          {finished ? <ImportResult job={finished} wsId={ws.id} /> : null}
        </div>
      </div>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this export?"
        confirmLabel="Delete"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/exports/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setItems((cur) => cur?.filter((e) => e.id !== gone) ?? null);
        }}
      >
        The archive is deleted from storage. The workspace is not affected.
      </ConfirmDialog>
    </Section>
  );
}

/* ------------------------------------------------------------------ retention */

const PRESETS = [30, 90, 180, 365];

function RetentionSection({ ws }: { ws: Workspace }) {
  const [data, setData] = useState<Retention | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"off" | "on">("off");
  const [days, setDays] = useState("90");
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<Retention>(`/workspaces/${ws.id}/retention`);
      setData(r);
      setMode(r.conversation_days ? "on" : "off");
      if (r.conversation_days) setDays(String(r.conversation_days));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const n = Number.parseInt(days, 10);
  const valid = mode === "off" || (Number.isFinite(n) && n >= 1 && n <= 36500);
  const value = mode === "off" ? null : n;
  const changed = data !== null && value !== data.conversation_days;
  const tightening = value !== null && (data?.conversation_days === null || (data?.conversation_days ?? Infinity) > value);

  const save = async () => {
    setBusy(true);
    setSaveError(null);
    setSaved(false);
    try {
      setData(await api<Retention>(`/workspaces/${ws.id}/retention`, { method: "PUT", body: { conversation_days: value } }));
      setSaved(true);
    } catch (e) {
      setSaveError(errorMessage(e));
      throw e;
    } finally {
      setBusy(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!valid || !changed) return;
    if (tightening) setConfirming(true);
    else save().catch(() => {});
  };

  const editable = data?.can_edit ?? false;
  return (
    <Section
      id="retention"
      title="Retention"
      description="Automatically delete conversations that have had no activity for a while. Checked once a day."
    >
      {error ? (
        <ErrorState title="Couldn't load retention" message={error} onRetry={load} className="py-4" />
      ) : !data ? (
        <div className="skeleton h-16" role="status" aria-label="Loading retention" />
      ) : (
        <form onSubmit={submit} className="flex flex-col gap-4">
          <fieldset className="flex flex-col gap-2" disabled={!editable || busy}>
            <legend className="sr-only">Conversation retention</legend>
            <label className="flex items-center gap-2 text-sm">
              <input type="radio" name="retention" checked={mode === "off"} onChange={() => setMode("off")} />
              Keep conversations until someone deletes them
            </label>
            <label className="flex flex-wrap items-center gap-2 text-sm">
              <input type="radio" name="retention" checked={mode === "on"} onChange={() => setMode("on")} />
              Delete conversations with no activity for
              <input
                type="number"
                className="input h-8 w-24"
                min={1}
                max={36500}
                value={days}
                aria-label="Days"
                onChange={(e) => {
                  setDays(e.target.value);
                  setMode("on");
                }}
              />
              days
            </label>
            {mode === "on" ? (
              <div className="ml-6 flex flex-wrap gap-1.5">
                {PRESETS.map((d) => (
                  <button key={d} type="button" className={`btn btn-sm ${n === d ? "btn-secondary" : "btn-ghost"}`} onClick={() => setDays(String(d))}>
                    {d} days
                  </button>
                ))}
              </div>
            ) : null}
          </fieldset>
          {!valid ? (
            <p className="text-xs text-danger" role="alert">
              Choose between 1 and 36500 days.
            </p>
          ) : null}
          {saveError ? <Alert kind="danger">{saveError}</Alert> : null}
          {saved && !changed ? <Alert kind="success">Retention saved.</Alert> : null}
          {editable ? (
            <div>
              <SubmitButton busy={busy} disabled={!valid || !changed}>
                Save retention
              </SubmitButton>
            </div>
          ) : (
            <p className="text-xs text-muted">Only workspace owners and admins can change retention.</p>
          )}
        </form>
      )}
      <ConfirmDialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Delete old conversations?"
        confirmLabel="Save and apply"
        danger
        onConfirm={save}
      >
        From tonight, conversations in <span className="font-semibold text-fg">{ws.name}</span> with no activity for {value} days are
        deleted for everyone, along with their messages. Conversations with an answer still running are skipped. This can&apos;t be undone.
      </ConfirmDialog>
    </Section>
  );
}

/** Data management sections for workspace settings. */
export function WorkspaceData({ ws }: { ws: Workspace }) {
  return (
    <>
      {canManage(ws.role) ? <ExportImport ws={ws} /> : null}
      <RetentionSection ws={ws} />
    </>
  );
}
