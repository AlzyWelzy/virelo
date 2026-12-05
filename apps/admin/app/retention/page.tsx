// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { RetentionPage } from "./RetentionPage";

export const metadata: Metadata = { title: "Data retention" };

export default function Page() {
  return <RetentionPage />;
}
