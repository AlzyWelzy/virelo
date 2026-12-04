// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { RunsPage } from "./RunsPage";

export const metadata: Metadata = { title: "Runs" };

export default function Page() {
  return <RunsPage />;
}
