// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { WorkspaceSettings } from "@/components/settings/WorkspaceSettings";

export const metadata: Metadata = { title: "Workspace settings" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <WorkspaceSettings workspaceId={id} />;
}
