// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { ProjectsPage } from "@/components/code/ProjectsPage";

export const metadata: Metadata = { title: "Code" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ProjectsPage workspaceId={id} />;
}
