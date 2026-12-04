// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { WorkforcePage } from "@/components/agents/WorkforcePage";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Workforce" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading…" />}>
      <WorkforcePage workspaceId={id} />
    </Suspense>
  );
}
