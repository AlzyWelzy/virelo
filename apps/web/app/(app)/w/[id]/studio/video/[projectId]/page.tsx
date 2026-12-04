// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { VideoEditorPage } from "@/components/creative/VideoEditor";

export const metadata: Metadata = { title: "Video editor" };

export default async function Page({ params }: { params: Promise<{ id: string; projectId: string }> }) {
  const { id, projectId } = await params;
  return <VideoEditorPage workspaceId={id} projectId={projectId} />;
}
