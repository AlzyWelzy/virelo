// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { SignupPage } from "./SignupPage";

export const metadata: Metadata = { title: "Sign-up" };

export default function Page() {
  return <SignupPage />;
}
