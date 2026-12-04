// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { UsagePage } from "./UsagePage";

export const metadata: Metadata = { title: "Usage" };

export default function Page() {
  return <UsagePage />;
}
