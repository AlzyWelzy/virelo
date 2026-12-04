// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { VideoProjectsPage } from "@/components/creative/VideoProjectsPage";

export const metadata: Metadata = { title: "Video editor" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <VideoProjectsPage workspaceId={id} />;
}
