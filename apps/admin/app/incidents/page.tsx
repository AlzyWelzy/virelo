// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { IncidentsPage } from "./IncidentsPage";

export const metadata: Metadata = { title: "Incidents" };

export default function Page() {
  return <IncidentsPage />;
}
