// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { SocialPage } from "@/components/social/SocialPage";
import { LoadingState } from "@/components/ui";

export const metadata: Metadata = { title: "Social media" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<LoadingState label="Loading social media…" />}>
      <SocialPage workspaceId={id} />
    </Suspense>
  );
}
