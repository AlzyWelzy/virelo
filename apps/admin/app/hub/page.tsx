// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { HubPage } from "./HubPage";

export const metadata: Metadata = { title: "Community Hub" };

export default function Page() {
  return <HubPage />;
}
