// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { HomePage } from "@/components/home/HomePage";

export const metadata: Metadata = { title: "Home" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <HomePage workspaceId={id} />;
}
