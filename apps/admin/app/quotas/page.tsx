// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { QuotasPage } from "./QuotasPage";

export const metadata: Metadata = { title: "Quotas" };

export default function Page() {
  return <QuotasPage />;
}
