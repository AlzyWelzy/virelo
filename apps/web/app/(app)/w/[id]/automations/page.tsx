// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { AutomationsPage } from "@/components/automation/AutomationsPage";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Automations" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading automations…" />}>
      <AutomationsPage workspaceId={id} />
    </Suspense>
  );
}
