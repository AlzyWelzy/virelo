// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { JobsPage } from "./JobsPage";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return <JobsPage />;
}
