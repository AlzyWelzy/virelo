// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { CapacityPage } from "./CapacityPage";

export const metadata: Metadata = { title: "Capacity" };

export default function Page() {
  return <CapacityPage />;
}
