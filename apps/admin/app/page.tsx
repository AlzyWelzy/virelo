// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { OverviewPage } from "./OverviewPage";

export const metadata: Metadata = { title: "Overview" };

export default function Page() {
  return <OverviewPage />;
}
