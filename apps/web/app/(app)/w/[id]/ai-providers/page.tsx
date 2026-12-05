// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { ProvidersPage } from "@/components/byok/ProvidersPage";

export const metadata: Metadata = { title: "AI providers" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ProvidersPage workspaceId={id} />;
}
