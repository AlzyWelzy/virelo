// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { IdentityPage } from "./IdentityPage";

export const metadata: Metadata = { title: "Sign-in providers" };

export default function Page() {
  return <IdentityPage />;
}
