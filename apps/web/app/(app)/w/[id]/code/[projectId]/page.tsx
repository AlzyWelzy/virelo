// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Ide } from "@/components/code/Ide";

export const metadata: Metadata = { title: "Code" };

export default async function Page({
  params,
  searchParams,
}: {
  params: Promise<{ id: string; projectId: string }>;
  searchParams: Promise<{ session?: string | string[] }>;
}) {
  const { id, projectId } = await params;
  const { session } = await searchParams;
  return <Ide workspaceId={id} projectId={projectId} sessionId={typeof session === "string" && session ? session : null} />;
}
