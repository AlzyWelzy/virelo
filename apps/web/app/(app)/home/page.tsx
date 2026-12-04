// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { CurrentHome } from "@/components/home/HomePage";

export const metadata: Metadata = { title: "Home" };

export default function Page() {
  return <CurrentHome />;
}
