// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { KnowledgePage } from "@/components/knowledge/KnowledgePage";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Knowledge" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading knowledge…" />}>
      <KnowledgePage workspaceId={id} />
    </Suspense>
  );
}
