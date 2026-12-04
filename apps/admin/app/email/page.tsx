// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { EmailPage } from "./EmailPage";

export const metadata: Metadata = { title: "Email" };

export default function Page() {
  return <EmailPage />;
}
