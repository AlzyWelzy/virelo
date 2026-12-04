// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { StatusPage } from "./StatusPage";

export const metadata: Metadata = { title: "Service status" };

export default function Page() {
  return <StatusPage />;
}
