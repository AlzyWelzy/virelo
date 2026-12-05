// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Alert, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { useApi } from "@/lib/hooks";

type Retention = { history_days: number; default_days: number };

export function RetentionPage() {
  const { data, error, reload } = useApi<Retention>("/api/admin/settings/retention");
  const [days, setDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (data) setDays(String(data.history_days));
  }, [data]);

  const parsed = /^\d{1,4}$/.test(days.trim()) ? Number(days.trim()) : NaN;
  const valid = Number.isInteger(parsed) && parsed >= 0 && parsed <= 3650;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid) return;
    setBusy(true);
    setResult(null);
    try {
      await api("/api/admin/settings/retention", { method: "PUT", body: { history_days: parsed } });
      setResult({ ok: true, text: parsed === 0 ? "History is now kept forever." : `History older than ${parsed} days is deleted every night.` });
      await reload(true);
    } catch (err) {
      setResult({ ok: false, text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Data retention" description="How long activity history is kept on this installation." />
      <Section
        title="Run and approval history"
        description="Automation runs with their steps, approval requests (automations and agent tool calls) and agent invocation logs older than this are deleted by the nightly maintenance (03:30 UTC), in batches. The audit log is never deleted."
      >
        {error && !data ? (
          <ErrorState title="Couldn't load retention settings" message={error} onRetry={() => void reload()} className="py-6" />
        ) : !data ? (
          <LoadingState />
        ) : (
          <form onSubmit={submit} className="flex max-w-md flex-col gap-4">
            <Field
              label="Keep history for (days)"
              htmlFor="history-days"
              hint={`0 keeps everything. Default: ${data.default_days} days. At most 3650.`}
              error={days.trim() && !valid ? "Enter a whole number from 0 to 3650." : null}
            >
              <input id="history-days" className="input" inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value)} />
            </Field>
            {result ? <Alert kind={result.ok ? "success" : "danger"}>{result.text}</Alert> : null}
            <div>
              <SubmitButton busy={busy} disabled={!valid || parsed === data.history_days}>
                Save
              </SubmitButton>
            </div>
          </form>
        )}
      </Section>
    </div>
  );
}
