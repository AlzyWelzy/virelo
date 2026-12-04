// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { HubPage } from "@/components/hub/HubPage";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Community Hub" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading the Hub…" />}>
      <HubPage workspaceId={id} />
    </Suspense>
  );
}
