// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { ExternalAIPage } from "./ExternalAIPage";

export const metadata: Metadata = { title: "External AI" };

export default function Page() {
  return <ExternalAIPage />;
}
