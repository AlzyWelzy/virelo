// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { IncidentDetailPage } from "./IncidentDetailPage";

export const metadata: Metadata = { title: "Incident" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <IncidentDetailPage id={id} />;
}
