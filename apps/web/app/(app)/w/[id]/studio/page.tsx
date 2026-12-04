// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { StudioPage } from "@/components/studio/StudioPage";

export const metadata: Metadata = { title: "Studio" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <StudioPage workspaceId={id} />;
}
