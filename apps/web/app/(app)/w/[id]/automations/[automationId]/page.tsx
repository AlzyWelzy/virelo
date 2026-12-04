// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { AutomationEditorPage } from "@/components/automation/AutomationEditor";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Automation" };

export default async function Page({ params }: { params: Promise<{ id: string; automationId: string }> }) {
  const { id, automationId } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading the workflow…" />}>
      <AutomationEditorPage workspaceId={id} automationId={automationId} />
    </Suspense>
  );
}
