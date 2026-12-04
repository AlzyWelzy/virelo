// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { FilesPage } from "@/components/files/FilesPage";

export const metadata: Metadata = { title: "Files" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <FilesPage workspaceId={id} />;
}
