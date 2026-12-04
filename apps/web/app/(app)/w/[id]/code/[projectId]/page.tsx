// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Ide } from "@/components/code/Ide";

export const metadata: Metadata = { title: "Code" };

export default async function Page({ params }: { params: Promise<{ id: string; projectId: string }> }) {
  const { id, projectId } = await params;
  return <Ide workspaceId={id} projectId={projectId} />;
}
