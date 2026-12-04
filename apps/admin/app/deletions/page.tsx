// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { DeletionsPage } from "./DeletionsPage";

export const metadata: Metadata = { title: "Account deletions" };

export default function Page() {
  return <DeletionsPage />;
}
