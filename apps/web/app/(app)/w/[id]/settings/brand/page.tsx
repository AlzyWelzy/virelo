// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { BrandKitsPage } from "@/components/creative/BrandKitsPage";

export const metadata: Metadata = { title: "Brand kits" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <BrandKitsPage workspaceId={id} />;
}
